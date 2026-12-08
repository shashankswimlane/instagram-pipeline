"""Measured visual statistics: palette, exposure, colour temperature, glints."""

from __future__ import annotations

import cv2
import numpy as np

from .models import VisualStats

_GLINT_PIXEL_VALUE = 245
_GLINT_MIN_FRACTION = 0.0005  # fraction of pixels that must be near-white
_GLINT_JUMP = 2.5  # a glint frame has >= this multiple of the shot's median highlight area


def dominant_colors(frames: list[np.ndarray], k: int = 5) -> list[str]:
    samples = np.concatenate(
        [cv2.resize(f, (64, 36), interpolation=cv2.INTER_AREA).reshape(-1, 3) for f in frames]
    ).astype(np.float32)
    if len(samples) < k:
        return []
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
    _, labels, centers = cv2.kmeans(samples, k, None, criteria, 3, cv2.KMEANS_PP_CENTERS)
    counts = np.bincount(labels.reshape(-1), minlength=k)
    order = np.argsort(-counts)
    return ["#%02x%02x%02x" % tuple(int(c) for c in centers[i][::-1]) for i in order]


def _warmth(frames: list[np.ndarray]) -> str:
    mean_bgr = np.mean([f.reshape(-1, 3).mean(axis=0) for f in frames], axis=0)
    diff = float(mean_bgr[2] - mean_bgr[0])  # R - B
    if diff > 12:
        return "warm"
    if diff < -12:
        return "cool"
    return "neutral"


def detect_glints(frames: list[np.ndarray], times_s: list[float]) -> tuple[int, list[float]]:
    """Find frames where specular highlights spike versus the shot's baseline."""
    if len(frames) < 3:
        return 0, []
    areas = np.array(
        [float((cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) >= _GLINT_PIXEL_VALUE).mean()) for f in frames]
    )
    baseline = max(float(np.median(areas)), _GLINT_MIN_FRACTION)
    is_glint = (areas > baseline * _GLINT_JUMP) & (areas > _GLINT_MIN_FRACTION)
    times: list[float] = []
    prev_flag = False
    for flag, t in zip(is_glint, times_s):
        if flag and not prev_flag:  # count each rising edge once
            times.append(round(t, 2))
        prev_flag = bool(flag)
    return len(times), times


def compute_visual_stats(frames: list[np.ndarray], times_s: list[float]) -> VisualStats:
    gray = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames]
    count, glint_times = detect_glints(frames, times_s)
    return VisualStats(
        palette=dominant_colors(frames),
        brightness=round(float(np.mean([g.mean() for g in gray])) / 255.0, 3),
        contrast=round(float(np.mean([g.std() for g in gray])) / 255.0, 3),
        warmth=_warmth(frames),
        glint_events=count,
        glint_times_s=glint_times,
    )
