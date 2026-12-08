"""Video probing and frame access built on OpenCV."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterator

import cv2
import numpy as np

from .errors import VideoReadError
from .models import VideoInfo

logger = logging.getLogger(__name__)


def probe_video(path: Path, has_audio: bool) -> VideoInfo:
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            raise VideoReadError(f"Cannot open video: {path.name}")
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    finally:
        cap.release()
    if frame_count <= 0 or width <= 0 or height <= 0:
        raise VideoReadError("Video has no readable frames.")
    return VideoInfo(
        duration_s=round(frame_count / fps, 2),
        fps=round(fps, 3),
        width=width,
        height=height,
        frame_count=frame_count,
        has_audio=has_audio,
    )


def iter_frames(path: Path, size: tuple[int, int] | None = None) -> Iterator[np.ndarray]:
    """Yield BGR frames sequentially, optionally resized to ``(width, height)``."""
    cap = cv2.VideoCapture(str(path))
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                return
            yield cv2.resize(frame, size, interpolation=cv2.INTER_AREA) if size else frame
    finally:
        cap.release()


def read_frames_at(path: Path, indices: list[int]) -> dict[int, np.ndarray]:
    """Read specific frames by index. Missing frames are omitted from the result."""
    cap = cv2.VideoCapture(str(path))
    frames: dict[int, np.ndarray] = {}
    try:
        for idx in indices:
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if ok:
                frames[idx] = frame
            else:
                logger.warning("Could not read frame %d of %s", idx, path.name)
    finally:
        cap.release()
    return frames


def read_range(path: Path, start: int, end: int, step: int = 1) -> list[tuple[int, np.ndarray]]:
    """Read frames ``start..end`` inclusive, keeping every ``step``-th one."""
    cap = cv2.VideoCapture(str(path))
    out: list[tuple[int, np.ndarray]] = []
    try:
        cap.set(cv2.CAP_PROP_POS_FRAMES, start)
        for idx in range(start, end + 1):
            ok, frame = cap.read()
            if not ok:
                break
            if (idx - start) % step == 0:
                out.append((idx, frame))
    finally:
        cap.release()
    return out


def encode_jpeg_b64(frame: np.ndarray, max_dim: int, quality: int) -> str:
    import base64

    h, w = frame.shape[:2]
    if max(h, w) > max_dim:
        scale = max_dim / max(h, w)
        frame = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise VideoReadError("JPEG encoding failed.")
    return base64.b64encode(buf).decode("ascii")
