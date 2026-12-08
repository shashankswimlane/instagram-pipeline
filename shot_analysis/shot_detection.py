"""Shot boundary detection: TransNetV2 with a histogram-based fallback."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Protocol

import cv2
import numpy as np

from .models import Shot, VideoInfo
from .video_io import iter_frames

logger = logging.getLogger(__name__)

_TN_SIZE = (48, 27)  # (width, height) expected by TransNetV2
_DISSOLVE_WINDOW = 3  # frames of elevated probability that mark a gradual transition


class ShotDetector(Protocol):
    name: str

    def detect(self, path: Path, info: VideoInfo) -> list[Shot]: ...


def boundaries_to_shots(
    cut_scores: np.ndarray,
    info: VideoInfo,
    threshold: float,
    min_shot_seconds: float,
) -> list[Shot]:
    """Convert per-frame transition scores into an ordered list of shots.

    ``cut_scores[i]`` is the probability that a transition happens at frame ``i``.
    Runs of consecutive frames above ``threshold`` form one transition; its
    centre is the boundary. A run longer than ``_DISSOLVE_WINDOW`` frames is
    classified as a gradual ("dissolve/fade") transition, otherwise a hard cut.
    """
    n = len(cut_scores)
    above = cut_scores > threshold
    boundaries: list[tuple[int, str]] = []  # (first frame of the new shot, kind)

    i = 0
    while i < n:
        if not above[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and above[j + 1]:
            j += 1
        kind = "dissolve/fade" if (j - i + 1) > _DISSOLVE_WINDOW else "hard cut"
        boundaries.append(((i + j) // 2 + 1, kind))
        i = j + 1

    min_frames = max(1, int(round(min_shot_seconds * info.fps)))
    starts: list[tuple[int, str]] = [(0, "start")]
    for frame, kind in boundaries:
        if frame <= 0 or frame >= n:
            continue
        if frame - starts[-1][0] < min_frames:
            continue  # flicker / duplicate detection
        starts.append((frame, kind))

    shots: list[Shot] = []
    for idx, (start, kind) in enumerate(starts):
        end = (starts[idx + 1][0] - 1) if idx + 1 < len(starts) else n - 1
        shots.append(
            Shot(
                index=idx + 1,
                start_frame=start,
                end_frame=end,
                start_s=round(start / info.fps, 2),
                end_s=round((end + 1) / info.fps, 2),
                transition_in=kind,
            )
        )
    return shots


class TransNetV2Detector:
    name = "TransNetV2"

    def __init__(self, threshold: float, min_shot_seconds: float) -> None:
        self._threshold = threshold
        self._min_shot_seconds = min_shot_seconds
        self._model = None

    def _load(self):
        if self._model is None:
            import torch
            from transnetv2_pytorch import TransNetV2

            model = TransNetV2()
            model.eval()
            self._model = model
            logger.info("TransNetV2 loaded on %s", getattr(model, "device", "cpu"))
        return self._model

    def detect(self, path: Path, info: VideoInfo) -> list[Shot]:
        import torch

        model = self._load()
        frames = [cv2.cvtColor(f, cv2.COLOR_BGR2RGB) for f in iter_frames(path, _TN_SIZE)]
        if not frames:
            return []
        tensor = torch.from_numpy(np.stack(frames)).to(getattr(model, "device", "cpu"))
        with torch.no_grad():
            single, _many = model.predict_frames(tensor, quiet=True)
        scores = single.cpu().numpy().reshape(-1)
        return boundaries_to_shots(scores, info, self._threshold, self._min_shot_seconds)


class HistogramDetector:
    """Dependency-free fallback: HSV histogram distance between adjacent frames."""

    name = "HSV-histogram (fallback)"

    def __init__(self, min_shot_seconds: float, z_threshold: float = 4.0, min_distance: float = 0.3) -> None:
        self._min_shot_seconds = min_shot_seconds
        self._z = z_threshold
        self._min_distance = min_distance  # absolute floor: robust z alone fires on near-zero noise

    def detect(self, path: Path, info: VideoInfo) -> list[Shot]:
        prev = None
        dists: list[float] = [0.0]
        for frame in iter_frames(path, (160, 90)):
            hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
            hist = cv2.calcHist([hsv], [0, 1], None, [32, 32], [0, 180, 0, 256])
            cv2.normalize(hist, hist)
            if prev is not None:
                dists.append(float(cv2.compareHist(prev, hist, cv2.HISTCMP_BHATTACHARYYA)))
            prev = hist
        arr = np.asarray(dists)
        median = np.median(arr)
        mad = np.median(np.abs(arr - median)) or 1e-6
        z = (arr - median) / (1.4826 * mad)
        scores = ((z > self._z) & (arr > self._min_distance)).astype(float)
        return boundaries_to_shots(scores, info, 0.5, self._min_shot_seconds)


def build_detector(threshold: float, min_shot_seconds: float) -> ShotDetector:
    """Return TransNetV2 if importable, otherwise the histogram fallback."""
    try:
        import torch  # noqa: F401
        import transnetv2_pytorch  # noqa: F401
    except ImportError:
        logger.warning("TransNetV2 unavailable; using histogram fallback detector.")
        return HistogramDetector(min_shot_seconds)
    return TransNetV2Detector(threshold, min_shot_seconds)
