"""On-screen text recognition with EasyOCR (lazy-loaded, CPU)."""

from __future__ import annotations

import logging
import re
from difflib import SequenceMatcher

import numpy as np

logger = logging.getLogger(__name__)


class TextReader:
    def __init__(self, languages: tuple[str, ...], min_confidence: float = 0.4) -> None:
        self._languages = list(languages)
        self._min_conf = min_confidence
        self._reader = None
        self._disabled = False

    def _get_reader(self):
        if self._reader is None and not self._disabled:
            try:
                import easyocr

                self._reader = easyocr.Reader(self._languages, gpu=False, verbose=False)
            except Exception as exc:  # missing dep or model download failure
                logger.warning("EasyOCR unavailable, on-screen text disabled: %s", exc)
                self._disabled = True
        return self._reader

    def read_detailed(self, frames: list[np.ndarray], times_s: list[float]) -> list[dict]:
        """Unique text items with screen position and the times (s) at which each was seen."""
        reader = self._get_reader()
        if reader is None:
            return []
        items: list[dict] = []
        for frame, t in zip(frames, times_s):
            h, w = frame.shape[:2]
            try:
                results = reader.readtext(frame)
            except Exception as exc:
                logger.warning("OCR failed on a frame: %s", exc)
                continue
            for box, text, conf in results:
                text = text.strip()
                if conf < self._min_conf or len(text) < 2:
                    continue
                cx = sum(p[0] for p in box) / len(box) / w
                cy = sum(p[1] for p in box) / len(box) / h
                position = screen_position(cx, cy)
                for item in items:
                    if _same(item["text"], text):
                        item["seen_at_s"].append(round(t, 2))
                        break
                else:
                    items.append({"text": text, "position": position, "seen_at_s": [round(t, 2)]})
        return items

    def read(self, frames: list[np.ndarray]) -> list[str]:
        """Return unique text strings found across ``frames`` in reading order."""
        reader = self._get_reader()
        if reader is None:
            return []
        seen: dict[str, None] = {}
        for frame in frames:
            try:
                for _box, text, conf in reader.readtext(frame):
                    text = text.strip()
                    if conf >= self._min_conf and len(text) >= 2:
                        seen.setdefault(text, None)
            except Exception as exc:
                logger.warning("OCR failed on a frame: %s", exc)
        return list(seen)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _same(a: str, b: str) -> bool:
    na, nb = _norm(a), _norm(b)
    return bool(na and nb) and (na == nb or SequenceMatcher(None, na, nb).ratio() >= 0.8)


def consolidate_text(per_shot: list[list[str]], persistent_ratio: float = 0.5, min_shots: int = 3) -> tuple[list[list[str]], list[str]]:
    """Separate watermark-style text (present in most shots) from per-shot text.

    OCR misspells the same logo differently in every shot, so strings are
    clustered by fuzzy match. Returns ``(per_shot_without_persistent, persistent)``.
    """
    clusters: list[tuple[str, set[int]]] = []  # (representative, shot indices)
    for i, texts in enumerate(per_shot):
        for text in texts:
            for rep, members in clusters:
                if _same(rep, text):
                    members.add(i)
                    break
            else:
                clusters.append((text, {i}))

    n = len(per_shot)
    persistent_reps = [
        rep for rep, members in clusters if n >= min_shots and len(members) / n >= persistent_ratio
    ]
    cleaned: list[list[str]] = []
    for texts in per_shot:
        kept: list[str] = []
        for text in texts:
            if any(_same(rep, text) for rep in persistent_reps):
                continue
            if not any(_same(k, text) for k in kept):  # drop near-duplicate misreads
                kept.append(text)
        cleaned.append(kept)
    return cleaned, persistent_reps


def screen_position(cx: float, cy: float) -> str:
    """Name the 3x3 grid cell of a point given as fractions of frame width/height."""
    vertical = "top" if cy < 1 / 3 else "bottom" if cy > 2 / 3 else "middle"
    horizontal = "left" if cx < 1 / 3 else "right" if cx > 2 / 3 else "center"
    if vertical == "middle" and horizontal == "center":
        return "center"
    return f"{vertical}-{horizontal}"


def matches_any(text: str, reps: list[str]) -> bool:
    return any(_same(rep, text) for rep in reps)
