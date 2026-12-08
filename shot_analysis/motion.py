"""Camera-motion estimation from dense frame sampling inside one shot."""

from __future__ import annotations

import cv2
import numpy as np

from .models import CameraMotion

_WORK_WIDTH = 320
_MIN_FRAMES = 3


def _label(pan: float, tilt: float, zoom: float, shake: float, width: int) -> str:
    # Thresholds are expressed relative to frame size so they hold across resolutions.
    move_thr = 0.04 * width  # px/s: ~4% of frame width per second
    zoom_thr = 3.0  # % per second
    parts: list[str] = []
    if zoom > zoom_thr:
        parts.append("dolly-in / zoom-in")
    elif zoom < -zoom_thr:
        parts.append("dolly-out / zoom-out")
    if abs(pan) > move_thr:
        # Scene content moves opposite to the camera.
        parts.append("pan right" if pan < 0 else "pan left")
    if abs(tilt) > move_thr:
        parts.append("tilt down" if tilt < 0 else "tilt up")
    if not parts:
        parts.append("handheld / jittery" if shake > 0.02 * width else "static")
    return ", ".join(parts)


def estimate_motion(frames: list[np.ndarray], times_s: list[float]) -> CameraMotion:
    """Estimate pan/tilt/zoom from a time-ordered list of BGR frames."""
    if len(frames) < _MIN_FRAMES or times_s[-1] <= times_s[0]:
        return CameraMotion(label="static (too short to measure)")

    scale = _WORK_WIDTH / frames[0].shape[1]
    gray = [
        cv2.cvtColor(cv2.resize(f, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        for f in frames
    ]
    width = gray[0].shape[1]

    dxs: list[float] = []
    dys: list[float] = []
    zooms: list[float] = []
    for prev, cur in zip(gray, gray[1:]):
        pts = cv2.goodFeaturesToTrack(prev, maxCorners=200, qualityLevel=0.01, minDistance=8)
        if pts is None or len(pts) < 8:
            continue
        nxt, status, _ = cv2.calcOpticalFlowPyrLK(prev, cur, pts, None)
        good = status.reshape(-1) == 1
        if good.sum() < 8:
            continue
        matrix, _ = cv2.estimateAffinePartial2D(pts[good], nxt[good], method=cv2.RANSAC)
        if matrix is None:
            continue
        dxs.append(float(matrix[0, 2]))
        dys.append(float(matrix[1, 2]))
        zooms.append(float(np.hypot(matrix[0, 0], matrix[1, 0])) - 1.0)

    if not dxs:
        return CameraMotion(label="static (no trackable features)")

    duration = times_s[-1] - times_s[0]
    pan = sum(dxs) / duration
    tilt = sum(dys) / duration
    zoom = (float(np.prod([1.0 + z for z in zooms])) - 1.0) * 100.0 / duration
    shake = float(np.std(dxs) + np.std(dys))
    return CameraMotion(
        label=_label(pan, tilt, zoom, shake, width),
        pan_px_per_s=round(pan / scale, 1),
        tilt_px_per_s=round(tilt / scale, 1),
        zoom_pct_per_s=round(zoom, 2),
        shake=round(shake / scale, 2),
    )
