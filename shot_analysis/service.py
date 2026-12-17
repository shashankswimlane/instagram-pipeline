"""Background job execution and result caching for shot analysis."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from .errors import VideoAnalysisError
from .models import Progress
from .report import render_markdown

logger = logging.getLogger(__name__)

_MAX_JOBS = 20


class Busy(RuntimeError):
    """Another analysis is already running."""


class Cancelled(Exception):
    """The video was deleted while it was being analysed."""


@dataclass
class Job:
    id: str
    video: str
    sha: str
    status: str = "queued"  # queued | running | done | error
    stage: str = "queued"
    message: str = "Queued"
    current: int = 0
    total: int = 0
    shots: list[dict[str, Any]] = field(default_factory=list)
    result: Optional[dict[str, Any]] = None
    error: Optional[str] = None
    cached: bool = False
    started_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    paused: bool = False  # True while the job is held at a step boundary
    cancelled: bool = False  # set by AnalysisService.cancel(); the job stops at its next step
    paused_at: Optional[float] = None
    mode: str = "full"  # full | resume (describe only missing shots) | restart (from scratch)
    _shot_done_at: list[float] = field(default_factory=list, repr=False)

    def hold(self) -> None:
        self.paused, self.paused_at = True, time.time()

    def release(self) -> None:
        # Shift the clock so elapsed time and the ETA ignore the time spent paused.
        if self.paused_at is not None:
            gap = time.time() - self.paused_at
            self.started_at += gap
            self._shot_done_at = [t + gap for t in self._shot_done_at]
        self.paused, self.paused_at = False, None

    def apply(self, p: Progress) -> None:
        if p.stage != self.stage or p.shot is not None:
            logger.info("Job %s: [%s] %s (%d/%d, %.0fs elapsed)", self.id, p.stage, p.message, p.current, p.total, time.time() - self.started_at)
        self.stage, self.message, self.current, self.total = p.stage, p.message, p.current, p.total
        if p.shot is not None:
            # one entry per shot number (a repeated report replaces the earlier one), in film order:
            # a resumed job reports the kept shots first and fills the gaps afterwards
            idx = (p.shot.get("shot") or {}).get("index")
            self.shots = [sh for sh in self.shots if (sh.get("shot") or {}).get("index") != idx]
            self.shots.append(p.shot)
            self.shots.sort(key=lambda sh: (sh.get("shot") or {}).get("index", 0))
            self._shot_done_at.append(time.time())

    def eta_seconds(self) -> Optional[int]:
        """Estimate from the average time per finished shot; None until two shots are done."""
        done = len(self._shot_done_at)
        if self.status != "running" or self.total <= 0 or done < 2:
            return None
        per_shot = (self._shot_done_at[-1] - self._shot_done_at[0]) / (done - 1)
        return int(per_shot * (self.total - done))

    def snapshot(self) -> dict[str, Any]:
        end = self.finished_at or self.paused_at or time.time()
        return {
            "job_id": self.id,
            "video": self.video,
            "status": self.status,
            "stage": self.stage,
            "message": self.message,
            "current": self.current,
            "total": self.total,
            "cached": self.cached,
            "elapsed_s": int(end - self.started_at),
            "eta_s": self.eta_seconds(),
            "shots": self.shots,
            "result": self.result,
            "error": self.error,
            "paused": self.paused,
            "mode": self.mode,
        }


def video_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class AnalysisService:
    """Runs one analysis at a time in a thread; identical videos are served from a cache."""

    def __init__(self, pipeline_factory: Callable[[], Any], responses_dir: Path,
                 on_finish: Optional[Callable[["Job"], None]] = None) -> None:
        self._factory = pipeline_factory
        self._on_finish = on_finish
        self._dir = responses_dir
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        # Pause/resume: jobs stop at the next step boundary (after the current shot) while
        # _resume is clear. The flag is kept on disk so a restart stays paused.
        self._state_path = responses_dir / "processing_state.json"
        self._resume = threading.Event()
        if self._load_paused():
            logger.info("Processing starts PAUSED (saved state)")
        else:
            self._resume.set()

    # ------------------------------------------------------------------ public

    def submit(self, video_path: Path, frames_per_shot: int | None = None, force: bool = False,
               mode: str = "full", previous: Optional[dict[str, Any]] = None) -> Job:
        """mode="resume" continues an unfinished analysis (only the shots without a description
        are sent to the LLM); mode="restart" re-analyses from scratch, ignoring any cache."""
        sha = video_sha256(video_path)
        if mode == "full" and not force:
            # Never throw away finished descriptions: a plain re-run of a video with an unfinished
            # earlier result (e.g. a job lost when the app restarted) continues it instead.
            partial = self.load_partial(sha)
            if partial is not None and self._load_cache(sha) is None:
                logger.info("%s has an unfinished earlier result: continuing it instead of starting over", video_path.name)
                mode, previous = "resume", partial
        if mode == "resume":
            previous = previous if previous and previous.get("shots") else self.load_partial(sha)
            if previous is None:
                logger.info("Resume of %s: no earlier result found, restarting from scratch", video_path.name)
                mode = "restart"
        if mode == "restart":
            force = True
        with self._lock:
            running = next((j for j in self._jobs.values() if j.status in ("queued", "running")), None)
            if running is not None:
                if running.sha == sha:
                    return running
                raise Busy("Another analysis is already running. Wait for it to finish.")

            job = Job(id=uuid.uuid4().hex[:12], video=video_path.name, sha=sha, mode=mode)
            self._jobs[job.id] = job
            self._evict()

            cached = None if (force or mode == "resume") else self._load_cache(sha)
            if cached is not None:
                job.result, job.cached = cached, True
                job.shots = cached["shots"]
                job.total = job.current = len(cached["shots"])
                job.status, job.stage, job.message = "done", "done", "Loaded from cache"
                job.finished_at = time.time()
                logger.info("Job %s: cache HIT for %s (sha %s…), %d shots, no LLM calls", job.id, video_path.name, sha[:8], job.total)
                self._notify(job)
                return job

            logger.info("Job %s: cache %s for %s (sha %s…); starting pipeline", job.id, "BYPASSED" if force else "MISS", video_path.name, sha[:8])
            job.status = "running"
            threading.Thread(target=self._run, args=(job, video_path, frames_per_shot, previous if mode == "resume" else None),
                             daemon=True).start()
            return job

    def get(self, job_id: str) -> Optional[Job]:
        return self._jobs.get(job_id)

    # ------------------------------------------------------------ pause/resume

    @property
    def paused(self) -> bool:
        return not self._resume.is_set()

    def pause(self) -> None:
        self._resume.clear()
        self._save_state()
        logger.info("Processing PAUSE requested")

    def resume(self) -> None:
        self._resume.set()
        self._save_state()
        logger.info("Processing RESUMED")

    def active_job(self) -> Optional[Job]:
        return next((j for j in self._jobs.values() if j.status in ("queued", "running")), None)

    def last_finished(self) -> Optional[Job]:
        done = [j for j in self._jobs.values() if j.finished_at]
        return max(done, key=lambda j: j.finished_at) if done else None

    def cancel_video(self, name_part: str) -> Optional[str]:
        """Stop the running/held job whose video name contains name_part (its file was
        deleted). It stops at its next step, also while paused. Returns the job id."""
        job = self.active_job()
        if job is None or name_part not in job.video:
            return None
        job.cancelled = True
        logger.info("Job %s: cancel requested (%s deleted)", job.id, name_part)
        return job.id

    def forget_video(self, name_part: str) -> None:
        """Drop finished jobs of a deleted video so nothing points at its files."""
        with self._lock:
            for jid in [j.id for j in self._jobs.values()
                        if name_part in j.video and j.status in ("done", "error")]:
                self._jobs.pop(jid, None)

    def delete_cache(self, sha: str) -> int:
        path = self._cache_path(sha)
        try:
            size = path.stat().st_size
            path.unlink()
            return size
        except OSError:
            return 0

    def _wait_if_paused(self, job: Job) -> None:
        if job.cancelled:
            raise Cancelled()
        if self._resume.is_set():
            return
        job.hold()
        self._save_state(job)
        logger.info("Job %s: paused at [%s] %d/%d", job.id, job.stage, job.current, job.total)
        while not self._resume.wait(1):
            if job.cancelled:
                job.release()
                raise Cancelled()
        job.release()
        logger.info("Job %s: resumed at [%s] %d/%d", job.id, job.stage, job.current, job.total)

    def _load_paused(self) -> bool:
        try:
            return bool(json.loads(self._state_path.read_text(encoding="utf-8")).get("paused"))
        except (OSError, ValueError):
            return False

    def _save_state(self, job: Optional[Job] = None) -> None:
        job = job or self.active_job()
        state = {"paused": self.paused, "saved_at": datetime.now().isoformat(timespec="seconds")}
        if job is not None:
            state["job"] = {"id": job.id, "video": job.video, "stage": job.stage,
                            "current": job.current, "total": job.total, "message": job.message}
        try:
            self._state_path.write_text(json.dumps(state, indent=1), encoding="utf-8")
        except OSError:
            logger.warning("Could not save processing state")

    # ----------------------------------------------------------------- private

    def _run(self, job: Job, video_path: Path, frames_per_shot: int | None,
             previous: Optional[dict[str, Any]] = None) -> None:
        try:
            pipeline = self._factory()

            def progress(p: Progress) -> None:
                job.apply(p)
                self._wait_if_paused(job)

            if previous is not None:
                result = pipeline.resume(video_path, previous, on_progress=progress)
            else:
                result = pipeline.run(video_path, frames_per_shot=frames_per_shot, on_progress=progress)
            payload = result.to_dict()
            payload["video"]["aspect_ratio"] = result.video.aspect_ratio
            payload["video"]["orientation"] = result.video.orientation
            payload["report_markdown"] = render_markdown(payload)
            payload["chat_context"] = render_markdown(payload, include_prompt=False)
            self._save(payload, job.sha)
            job.result = payload
            job.shots = payload["shots"]
            job.status, job.stage, job.message = "done", "done", "Analysis complete"
            logger.info("Job %s: DONE in %.0fs, %d shots, warnings=%s, prompt=%s chars",
                        job.id, time.time() - job.started_at, len(payload["shots"]), payload["warnings"], len(payload["recreation_prompt"]))
        except Cancelled:
            logger.info("Job %s: stopped, its video was deleted", job.id)
            job.status, job.error = "error", "Cancelled: the video was deleted"
        except VideoAnalysisError as exc:
            logger.error("Job %s: failed: %s", job.id, exc)
            job.status, job.error = "error", str(exc)
        except Exception as exc:  # surface any failure to the UI instead of dying silently
            logger.exception("Shot analysis job %s failed", job.id)
            job.status, job.error = "error", f"{type(exc).__name__}: {exc}"
        finally:
            job.finished_at = time.time()
            self._notify(job)

    def _notify(self, job: Job) -> None:
        if self._on_finish is None:
            return
        try:
            self._on_finish(job)
        except Exception:  # history bookkeeping must never break an analysis
            logger.exception("on_finish callback failed for job %s", job.id)

    def _evict(self) -> None:
        if len(self._jobs) > _MAX_JOBS:
            finished = sorted((j for j in self._jobs.values() if j.status in ("done", "error")), key=lambda j: j.started_at)
            for old in finished[: len(self._jobs) - _MAX_JOBS]:
                self._jobs.pop(old.id, None)

    def _cache_path(self, sha: str) -> Path:
        return self._dir / f"shots_cache_{sha[:16]}.json"

    def _load_cache(self, sha: str) -> Optional[dict[str, Any]]:
        path = self._cache_path(sha)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            data["report_markdown"] = render_markdown(data)
            data["chat_context"] = render_markdown(data, include_prompt=False)
            return data
        except (OSError, ValueError, KeyError):
            logger.warning("Ignoring unreadable cache file %s", path.name)
            return None

    def _save(self, payload: dict[str, Any], sha: str) -> None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        text = json.dumps(payload, indent=2, ensure_ascii=False)
        (self._dir / f"shots_{stamp}.json").write_text(text, encoding="utf-8")
        # Only complete, warning-free results are reusable; partial ones would hide a retry.
        # A partial one is kept separately so Resume can continue it instead of starting over.
        if payload.get("recreation_prompt") and not payload.get("warnings"):
            self._cache_path(sha).write_text(text, encoding="utf-8")
            self._partial_path(sha).unlink(missing_ok=True)
        else:
            self._partial_path(sha).write_text(text, encoding="utf-8")

    def _partial_path(self, sha: str) -> Path:
        return self._dir / f"shots_partial_{sha[:16]}.json"

    def save_partial(self, sha: str, result: dict[str, Any]) -> None:
        """Remember an unfinished result (e.g. one stored by the Instagram pipeline) for Resume."""
        self._partial_path(sha).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")

    def load_partial(self, sha: str) -> Optional[dict[str, Any]]:
        try:
            data = json.loads(self._partial_path(sha).read_text(encoding="utf-8"))
            return data if data.get("shots") else None
        except (OSError, ValueError):
            return None
