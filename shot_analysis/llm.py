"""Groq vision/text calls with retry and tolerant JSON parsing."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from groq import Groq

from .config import Settings
from .errors import RateLimitExhausted
from .models import AudioInfo, Shot, ShotMeasurements, VideoInfo
from .structured import add_flat_fields
from .prompts import SHOT_SCHEMA, SHOT_SYSTEM, SYNTHESIS_SYSTEM

logger = logging.getLogger(__name__)

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


def _strip_reasoning(text: str) -> str:
    return _THINK_RE.sub("", text).strip()


def parse_json_object(text: str) -> dict[str, Any]:
    """Parse the first JSON object in ``text``, tolerating code fences and prose."""
    text = _strip_reasoning(text)
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    candidate = fenced.group(1) if fenced else text[text.find("{") : text.rfind("}") + 1]
    try:
        value = json.loads(candidate)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"Model did not return valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("Model JSON was not an object.")
    return value


class RequestTooLarge(RuntimeError):
    """The provider rejected the request as larger than its per-minute input limit (HTTP 413)."""


class TokenBudget:
    """Rolling 60 s window that delays requests so token usage stays under a cap."""

    def __init__(self, tokens_per_minute: int, clock=time.monotonic, sleep=time.sleep) -> None:
        self._cap = tokens_per_minute
        self._events: list[tuple[float, int]] = []
        self._clock, self._sleep = clock, sleep

    def wait_for(self, estimate: int) -> None:
        estimate = min(estimate, self._cap)  # a single request larger than the cap can never fit
        while True:
            now = self._clock()
            self._events = [(t, n) for t, n in self._events if now - t < 60.0]
            used = sum(n for _, n in self._events)
            if used + estimate <= self._cap or not self._events:
                return
            wait = 60.0 - (now - self._events[0][0]) + 0.1
            logger.info("Token budget: waiting %.0fs (used %d/%d)", wait, used, self._cap)
            self._sleep(max(wait, 0.1))

    def record(self, tokens: int) -> None:
        self._events.append((self._clock(), tokens))


def _is_oversized(exc: Exception) -> bool:
    return getattr(exc, "status_code", None) == 413


def _is_daily_limit(exc: Exception) -> bool:
    return getattr(exc, "status_code", None) == 429 and "per day" in str(exc).lower()


class GroqLLM:
    def __init__(self, client: Groq, settings: Settings) -> None:
        self._client = client
        self._s = settings
        self._budget = TokenBudget(settings.tokens_per_minute)
        self._last_cost = 3500  # refined from observed usage after the first call
        self.truncated = False  # True if the most recent completion hit max_tokens

    def _complete(self, messages: list[dict[str, Any]], max_tokens: int) -> str:
        last: Exception | None = None
        for attempt in range(1, self._s.llm_retries + 1):
            try:
                self._budget.wait_for(self._last_cost)
                resp = self._client.chat.completions.create(
                    model=self._s.vision_model,
                    messages=messages,
                    max_completion_tokens=max_tokens,
                    temperature=self._s.llm_temperature,
                )
                usage = getattr(resp, "usage", None)
                if usage is not None:
                    self._budget.record(usage.total_tokens)
                    self._last_cost = usage.prompt_tokens + max_tokens
                self.truncated = resp.choices[0].finish_reason == "length"
                if self.truncated:
                    logger.warning("Completion hit max_tokens (%d) and was cut off.", max_tokens)
                return _strip_reasoning(resp.choices[0].message.content or "")
            except Exception as exc:
                if _is_oversized(exc):
                    raise RequestTooLarge(f"Request exceeds the provider's size limit: {exc}") from exc
                if _is_daily_limit(exc):
                    raise RateLimitExhausted(
                        "Groq daily token quota for this model is exhausted. "
                        "Wait for it to reset or upgrade the Groq tier."
                    ) from exc
                last = exc
                wait = self._s.llm_retry_backoff_s * attempt
                if getattr(exc, "status_code", None) == 429 and "per minute" in str(exc).lower():
                    wait = max(wait, 61)  # a per-minute token limit (e.g. a free key's OTPM): wait for the next minute
                logger.warning("Groq call failed (attempt %d/%d): %s", attempt, self._s.llm_retries, exc)
                if attempt < self._s.llm_retries:
                    time.sleep(wait)
        raise RuntimeError(f"Groq request failed after {self._s.llm_retries} attempts: {last}")

    def describe_shot(
        self,
        shot: Shot,
        frames_b64: list[str],
        frame_times_s: list[float],
        measurements: ShotMeasurements,
        audio_text: str,
        video: VideoInfo,
    ) -> dict[str, Any]:
        m = measurements
        facts = (
            f"Video: {video.width}x{video.height} ({video.aspect_ratio}, {video.orientation}), "
            f"{video.fps} fps, {video.duration_s}s total.\n"
            f"Shot {shot.index}: {shot.start_s}s-{shot.end_s}s ({shot.duration_s}s), "
            f"entered via {shot.transition_in}.\n"
            f"Measured camera motion: {m.motion.label} "
            f"(pan {m.motion.pan_px_per_s} px/s, tilt {m.motion.tilt_px_per_s} px/s, "
            f"zoom {m.motion.zoom_pct_per_s} %/s, shake {m.motion.shake}).\n"
            f"Measured palette: {', '.join(m.visual.palette)}; brightness {m.visual.brightness}, "
            f"contrast {m.visual.contrast}, colour temperature {m.visual.warmth}.\n"
            f"Sparkle/glint events: {m.visual.glint_events} at {m.visual.glint_times_s} s.\n"
            f"On-screen text (OCR): {m.on_screen_text or 'none'}.\n"
            f"Speech during shot: {audio_text or 'none'}."
        )
        content: list[dict[str, Any]] = [
            {"type": "text", "text": f"{facts}\n\nReturn JSON matching this schema:\n{SHOT_SCHEMA}"}
        ]
        for b64, t in zip(frames_b64, frame_times_s):
            content.append({"type": "text", "text": f"Frame at {t:.2f}s:"})
            content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})

        try:
            raw = self._complete(
                [{"role": "system", "content": SHOT_SYSTEM}, {"role": "user", "content": content}],
                self._s.shot_max_tokens,
            )
        except RequestTooLarge:
            if len(frames_b64) <= 2:
                raise
            # Groq prices every image at a high fixed cost: keep only the first and last frame.
            logger.warning("Shot %d: request too large with %d frames, retrying with first+last only.", shot.index, len(frames_b64))
            return self.describe_shot(
                shot, [frames_b64[0], frames_b64[-1]], [frame_times_s[0], frame_times_s[-1]], measurements, audio_text, video
            )
        try:
            return add_flat_fields(parse_json_object(raw))
        except ValueError:
            logger.warning("Shot %d: unparseable JSON, retrying once.", shot.index)
            raw = self._complete(
                [
                    {"role": "system", "content": SHOT_SYSTEM},
                    {"role": "user", "content": content},
                    {"role": "assistant", "content": raw},
                    {"role": "user", "content": "That was not valid JSON. Reply with ONLY the JSON object."},
                ],
                self._s.shot_max_tokens,
            )
            return add_flat_fields(parse_json_object(raw))

    def synthesize(self, payload: dict[str, Any]) -> str:
        body = fit_payload(payload, self._s.synthesis_input_budget)
        return self._complete(
            [{"role": "system", "content": SYNTHESIS_SYSTEM}, {"role": "user", "content": body}],
            self._s.synthesis_max_tokens,
        )


def build_synthesis_payload(
    video: VideoInfo, audio: AudioInfo, shots: list[dict[str, Any]], persistent_text: list[str] | None = None
) -> dict[str, Any]:
    return {
        "video": {
            "duration_s": video.duration_s,
            "fps": video.fps,
            "resolution": f"{video.width}x{video.height}",
            "aspect_ratio": video.aspect_ratio,
            "orientation": video.orientation,
            "shot_count": len(shots),
        },
        "audio": {
            "available": audio.available,
            "tempo_bpm": audio.tempo_bpm,
            "energy": audio.energy,
            "language": audio.language,
            "transcript": audio.transcript,
        },
        "persistent_on_screen_text_logos_watermarks": persistent_text or [],
        "shots": shots,
    }


_HEAVY_KEYS = {"video_prompt", "structured_prompt", "model_prompts"}


def shot_payload(report: dict[str, Any]) -> dict[str, Any]:
    """Compact per-shot record for the synthesis prompt, from a ``ShotReport`` as a dict."""
    shot, m = report["shot"], report["measurements"]
    return {
        "shot": shot["index"],
        "start_s": shot["start_s"],
        "end_s": shot["end_s"],
        "duration_s": round(shot["end_s"] - shot["start_s"], 2),
        "transition_in": shot["transition_in"],
        "measured": {
            "camera_motion": m["motion"]["label"],
            "palette": m["visual"]["palette"],
            "colour_temperature": m["visual"]["warmth"],
            "brightness": m["visual"]["brightness"],
            "contrast": m["visual"]["contrast"],
            "glint_events": m["visual"]["glint_events"],
            "on_screen_text": m["on_screen_text"],
        },
        # video_prompt duplicates the flat fields and would blow the synthesis input budget.
        "description": {k: v for k, v in (report["description"] or {}).items() if k not in _HEAVY_KEYS}
        or {"error": report["error"]},
    }


def _estimate_tokens(text: str) -> int:
    return len(text) // 4 + 1


def _truncate_strings(value: Any, limit: int) -> Any:
    if isinstance(value, str):
        return value if len(value) <= limit else value[: limit - 1] + "…"
    if isinstance(value, list):
        return [_truncate_strings(v, limit) for v in value]
    if isinstance(value, dict):
        return {k: _truncate_strings(v, limit) for k, v in value.items()}
    return value


def fit_payload(payload: dict[str, Any], max_tokens: int) -> str:
    """Serialise ``payload`` compactly, shedding low-value detail until it fits ``max_tokens``.

    Order of loss: numeric stats, extra palette colours, then long free-text values.
    Shot count, timing, transitions, camera motion and the LLM summaries are kept.
    """
    def dump(p: dict[str, Any]) -> str:
        return json.dumps(p, separators=(",", ":"), ensure_ascii=False)

    text = dump(payload)
    if _estimate_tokens(text) <= max_tokens:
        return text

    slim = json.loads(text)
    for shot in slim["shots"]:
        measured = shot.get("measured", {})
        for key in ("brightness", "contrast"):
            measured.pop(key, None)
        measured["palette"] = measured.get("palette", [])[:3]
    text = dump(slim)
    for limit in (220, 160, 110, 70):
        if _estimate_tokens(text) <= max_tokens:
            break
        text = dump(_truncate_strings(slim, limit))
    if _estimate_tokens(text) > max_tokens:
        logger.warning("Synthesis payload still ~%d tokens after trimming (budget %d).", _estimate_tokens(text), max_tokens)
    return text
