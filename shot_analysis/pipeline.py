"""Orchestrates detection -> measurement -> description -> synthesis."""

from __future__ import annotations

import logging
import time
from dataclasses import asdict
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from groq import Groq
from .groq_keys import make_client

from .audio import analyze_audio, transcript_between
from .config import Settings
from .errors import RateLimitExhausted
from .llm import GroqLLM, build_synthesis_payload, shot_payload
from .models import (
    AudioInfo,
    CameraMotion,
    VisualStats,
    Progress,
    Shot,
    ShotAnalysisResult,
    ShotMeasurements,
    ShotReport,
    VideoInfo,
)
from .motion import estimate_motion
from .model_prompts import render_all
from .ocr import TextReader, consolidate_text
from .structured import build_structured_prompt
from .shot_detection import ShotDetector, build_detector
from .video_io import encode_jpeg_b64, probe_video, read_frames_at, read_range
from .visual import compute_visual_stats

logger = logging.getLogger(__name__)

_MOTION_SAMPLES = 24  # max frames used for optical flow per shot
_KEYFRAME_INSETS = {1: (0.5,), 2: (0.15, 0.85), 3: (0.1, 0.5, 0.9)}


def pick_keyframe_indices(shot: Shot, count: int) -> list[int]:
    """Choose ``count`` distinct frame indices inside a shot, inset from its edges.

    The inset avoids frames that blend with the neighbouring shot on dissolves.
    """
    span = shot.end_frame - shot.start_frame
    if count in _KEYFRAME_INSETS:
        fractions = _KEYFRAME_INSETS[count]
    else:
        fractions = tuple(np.linspace(0.1, 0.9, count))
    indices = [shot.start_frame + int(round(f * span)) for f in fractions]
    return sorted(dict.fromkeys(indices))  # unique, ordered


class ShotAnalysisPipeline:
    def __init__(
        self,
        settings: Settings,
        keyframes_dir: Path,
        keyframes_url_prefix: str = "/static/keyframes",
        detector: ShotDetector | None = None,
        llm: GroqLLM | None = None,
    ) -> None:
        self._s = settings
        self._keyframes_dir = keyframes_dir
        self._quota_exhausted = False
        self._frames_per_shot = settings.frames_per_shot
        self._url_prefix = keyframes_url_prefix.rstrip("/")
        self._client = make_client(settings.groq_api_key)
        self._llm = llm or GroqLLM(self._client, settings)
        self._ocr = TextReader(settings.ocr_languages)
        self._detector = detector or build_detector(settings.cut_threshold, settings.min_shot_seconds)
        keyframes_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ public

    def run(
        self,
        video_path: Path,
        frames_per_shot: int | None = None,
        on_progress: Callable[[Progress], None] | None = None,
    ) -> ShotAnalysisResult:
        t0 = time.perf_counter()
        emit = on_progress or (lambda _p: None)
        self._frames_per_shot = max(1, min(frames_per_shot or self._s.frames_per_shot, 6))

        emit(Progress("audio", "Transcribing audio and measuring tempo…"))
        t = time.perf_counter()
        audio = analyze_audio(video_path, self._client, self._s.whisper_model)
        logger.info("Audio stage: available=%s, transcript=%d chars, tempo=%s, %.1fs", audio.available, len(audio.transcript), audio.tempo_bpm, time.perf_counter() - t)
        info = probe_video(video_path, has_audio=audio.available)
        logger.info("Video %s: %.2fs @ %.2f fps, %dx%d", video_path.name, info.duration_s, info.fps, info.width, info.height)

        emit(Progress("detect", f"Detecting shot boundaries with {self._detector.name}…"))
        t = time.perf_counter()
        shots = self._detector.detect(video_path, info)
        logger.info("Detection stage: %d shot(s) in %.1fs", len(shots), time.perf_counter() - t)
        if not shots:
            raise RuntimeError("No shots detected.")
        if len(shots) > self._s.max_shots:
            logger.warning("Detected %d shots; truncating to %d.", len(shots), self._s.max_shots)
            shots = shots[: self._s.max_shots]
        logger.info("%s found %d shot(s).", self._detector.name, len(shots))

        warnings: list[str] = []
        self._quota_exhausted = False
        reports: list[ShotReport] = []
        for shot in shots:
            emit(Progress("shots", f"Analysing shot {shot.index} of {len(shots)}…", len(reports), len(shots)))
            t = time.perf_counter()
            report = self._analyze_shot(video_path, shot, info, audio, warnings)
            logger.info("Shot %d/%d (%.2f-%.2fs) done in %.1fs: described=%s error=%s", shot.index, len(shots), shot.start_s, shot.end_s,
                        time.perf_counter() - t, bool(report.description), report.error)
            reports.append(report)
            emit(Progress("shots", f"Finished shot {shot.index} of {len(shots)}", len(reports), len(shots), asdict(report)))

        # Logos/watermarks recur in every shot; report them once instead of per shot.
        cleaned, persistent = consolidate_text([r.measurements.on_screen_text for r in reports])
        for report, texts in zip(reports, cleaned):
            report.measurements.on_screen_text = texts
        return self._finish(info, audio, reports, persistent, warnings, emit, t0)

    def resume(
        self,
        video_path: Path,
        previous: dict,
        on_progress: Callable[[Progress], None] | None = None,
    ) -> ShotAnalysisResult:
        """Continue an interrupted analysis: keep every shot that already has a description
        (and all measurements), describe only the missing shots, then write the final prompt.
        Uses one LLM call per missing shot instead of re-running the whole reel."""
        t0 = time.perf_counter()
        emit = on_progress or (lambda _p: None)
        info = _video_info(previous["video"])
        audio = _audio_info(previous.get("audio") or {})
        reports = [_report_from_dict(d) for d in previous["shots"]]
        persistent = list(previous.get("persistent_text") or [])
        todo = {id(r) for r in reports if not _described(r.description)}
        logger.info("Resume %s: %d of %d shot(s) need a description", video_path.name, len(todo), len(reports))

        warnings: list[str] = []
        self._quota_exhausted = False
        # Show everything that is already done straight away, then fill in only the gaps.
        kept = len(reports) - len(todo)
        done = 0
        for report in reports:
            if id(report) not in todo:
                done += 1
                emit(Progress("shots", f"Kept {kept} described shot(s) from the earlier run", done, len(reports), asdict(report)))
        for report in reports:
            if id(report) in todo:
                emit(Progress("shots", f"Resuming: describing shot {report.shot.index} of {len(reports)} "
                                       f"({kept} already done)…", done, len(reports)))
                self._describe_existing(video_path, report, info, audio, warnings)
                done += 1
                emit(Progress("shots", f"Finished shot {report.shot.index} of {len(reports)}", done, len(reports), asdict(report)))
        return self._finish(info, audio, reports, persistent, warnings, emit, t0)

    def _describe_existing(self, path: Path, report: ShotReport, info: VideoInfo, audio: AudioInfo,
                           warnings: list[str]) -> None:
        if self._quota_exhausted:
            report.error = "Skipped: LLM quota exhausted."
            return
        frames: list[np.ndarray] = []
        for url in report.keyframe_urls:  # the keyframes saved by the first run
            img = cv2.imread(str(self._keyframes_dir / Path(url).name))
            if img is not None:
                frames.append(img)
        if not frames and path.is_file():  # fall back to reading them from the video again
            idx = [int(round(t * info.fps)) for t in report.measurements.frame_times_s] or \
                pick_keyframe_indices(report.shot, self._frames_per_shot)
            frames = list(read_frames_at(path, idx).values())
        if not frames:
            report.error = "Could not read the keyframes of this shot."
            return
        dim = int(self._s.frame_max_dim * min(1.0, (3 / max(len(frames), 1)) ** 0.5))
        b64 = [encode_jpeg_b64(f, dim, self._s.jpeg_quality) for f in frames]
        try:
            report.description = self._llm.describe_shot(
                report.shot, b64, report.measurements.frame_times_s, report.measurements,
                transcript_between(audio, report.shot.start_s, report.shot.end_s), info)
            report.error = None
        except RateLimitExhausted as exc:
            self._quota_exhausted = True
            warnings.append(str(exc))
            report.error = str(exc)
        except Exception as exc:  # keep going; the shot stays pending
            logger.error("Shot %d description failed: %s", report.shot.index, exc)
            report.error = str(exc)
        time.sleep(self._s.request_pause_s)

    def _finish(self, info: VideoInfo, audio: AudioInfo, reports: list[ShotReport], persistent: list[str],
                warnings: list[str], emit: Callable[[Progress], None], t0: float) -> ShotAnalysisResult:
        self._attach_structured_prompts(reports, info, audio, persistent)

        prompt = ""
        emit(Progress("synthesis", "Writing the recreation prompt…", len(reports), len(reports)))
        if self._quota_exhausted:
            warnings.append("Final prompt not generated: LLM quota exhausted. Per-shot measurements are still valid.")
        else:
            payload = build_synthesis_payload(
                info, audio, [shot_payload(asdict(r)) for r in reports], persistent
            )
            try:
                prompt = self._llm.synthesize(payload)
                if getattr(self._llm, "truncated", False):
                    warnings.append("Recreation prompt was cut off by the output token limit; raise SYNTHESIS_MAX_TOKENS.")
            except RateLimitExhausted as exc:
                warnings.append(str(exc))
            except RuntimeError as exc:
                logger.error("Synthesis failed: %s", exc)
                warnings.append(f"Synthesis failed: {exc}")

        logger.info("Analysis finished in %.1fs", time.perf_counter() - t0)
        return ShotAnalysisResult(
            video=info,
            audio=audio,
            shots=reports,
            recreation_prompt=prompt,
            detector=self._detector.name,
            model=self._s.vision_model,
            persistent_text=persistent,
            warnings=warnings,
        )

    # ----------------------------------------------------------------- private

    @staticmethod
    def _attach_structured_prompts(reports: list[ShotReport], info: VideoInfo, audio: AudioInfo, persistent: list[str]) -> None:
        """Build each shot's full prompt (needs the next shot's transition and consolidated logo text)."""
        for i, report in enumerate(reports):
            if not report.description.get("video_prompt"):
                continue
            next_transition = reports[i + 1].shot.transition_in if i + 1 < len(reports) else None
            voiceover = transcript_between(audio, report.shot.start_s, report.shot.end_s)
            sp = build_structured_prompt(report, next_transition, info, audio, voiceover, persistent)
            report.description["structured_prompt"] = sp
            report.description["model_prompts"] = render_all(sp)

    def _analyze_shot(
        self, path: Path, shot: Shot, info: VideoInfo, audio: AudioInfo, warnings: list[str]
    ) -> ShotReport:
        key_idx = pick_keyframe_indices(shot, self._frames_per_shot)
        key_frames = read_frames_at(path, key_idx)
        key_idx = [i for i in key_idx if i in key_frames]

        step = max(1, (shot.end_frame - shot.start_frame + 1) // _MOTION_SAMPLES)
        dense = read_range(path, shot.start_frame, shot.end_frame, step)
        dense_frames = [f for _, f in dense]
        dense_times = [i / info.fps for i, _ in dense]

        if not key_frames and not dense_frames:
            return self._failed_report(shot, "Could not read any frames for this shot.")

        measure_frames = dense_frames or list(key_frames.values())
        measure_times = dense_times or [i / info.fps for i in key_idx]
        motion = estimate_motion(dense_frames, dense_times)
        visual = compute_visual_stats(measure_frames, measure_times)
        ocr_frames = [key_frames[i] for i in key_idx] or measure_frames[:1]
        ocr_times = [i / info.fps for i in key_idx] or measure_times[:1]
        overlays = self._ocr.read_detailed(ocr_frames, ocr_times)
        text = [o["text"] for o in overlays]

        measurements = ShotMeasurements(
            motion=motion,
            visual=visual,
            on_screen_text=text,
            frame_times_s=[round(i / info.fps, 2) for i in key_idx],
            text_overlays=overlays,
        )

        urls = self._save_keyframes(path, shot, key_idx, key_frames)
        # Keep the total image budget constant when more than 3 frames are requested.
        dim = int(self._s.frame_max_dim * min(1.0, (3 / max(len(key_idx), 1)) ** 0.5))
        b64 = [encode_jpeg_b64(key_frames[i], dim, self._s.jpeg_quality) for i in key_idx]

        description: dict = {}
        error: str | None = None
        if self._quota_exhausted:
            return ShotReport(shot, measurements, description, urls, error="Skipped: LLM quota exhausted.")
        try:
            description = self._llm.describe_shot(
                shot,
                b64,
                measurements.frame_times_s,
                measurements,
                transcript_between(audio, shot.start_s, shot.end_s),
                info,
            )
        except RateLimitExhausted as exc:
            self._quota_exhausted = True
            warnings.append(str(exc))
            error = str(exc)
        except Exception as exc:  # keep the run alive; surface per-shot failure
            logger.error("Shot %d description failed: %s", shot.index, exc)
            error = str(exc)
        time.sleep(self._s.request_pause_s)

        return ShotReport(shot=shot, measurements=measurements, description=description, keyframe_urls=urls, error=error)

    def _save_keyframes(self, path: Path, shot: Shot, indices: list[int], frames: dict[int, np.ndarray]) -> list[str]:
        urls: list[str] = []
        for n, idx in enumerate(indices, start=1):
            name = f"{path.stem}_shot{shot.index:02d}_f{n}.jpg"
            cv2.imwrite(str(self._keyframes_dir / name), frames[idx])
            urls.append(f"{self._url_prefix}/{name}")
        return urls

    @staticmethod
    def _failed_report(shot: Shot, message: str) -> ShotReport:
        from .models import CameraMotion, VisualStats

        return ShotReport(
            shot=shot,
            measurements=ShotMeasurements(CameraMotion("unknown"), VisualStats(), [], []),
            description={},
            keyframe_urls=[],
            error=message,
        )


# ------------------------------------------------------------------ resume helpers
def _described(description: dict) -> bool:
    return bool(description) and bool(description.get("summary") or description.get("video_prompt"))


def _pick(cls, data: dict):
    from dataclasses import fields
    names = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in (data or {}).items() if k in names})


def _video_info(d: dict) -> VideoInfo:
    return _pick(VideoInfo, d)


def _audio_info(d: dict) -> AudioInfo:
    return _pick(AudioInfo, d)


def _report_from_dict(d: dict) -> ShotReport:
    m = d.get("measurements") or {}
    measurements = ShotMeasurements(
        motion=_pick(CameraMotion, m.get("motion") or {"label": "unknown"}),
        visual=_pick(VisualStats, m.get("visual") or {}),
        on_screen_text=list(m.get("on_screen_text") or []),
        frame_times_s=list(m.get("frame_times_s") or []),
        text_overlays=list(m.get("text_overlays") or []),
    )
    description = dict(d.get("description") or {})
    description.pop("structured_prompt", None)  # rebuilt for every shot at the end
    description.pop("model_prompts", None)
    return ShotReport(shot=_pick(Shot, d["shot"]), measurements=measurements, description=description,
                      keyframe_urls=list(d.get("keyframe_urls") or []), error=d.get("error"))


def completeness(result: dict) -> dict:
    """How finished an analysis is: described shots, total shots, whether the final prompt exists."""
    shots = (result or {}).get("shots") or []
    described = sum(1 for s in shots if _described(s.get("description") or {}))
    prompt = bool((result or {}).get("recreation_prompt"))
    return {"described": described, "shots": len(shots), "prompt": prompt,
            "pending": bool(shots) and (described < len(shots) or not prompt)}
