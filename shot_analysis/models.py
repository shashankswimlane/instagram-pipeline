"""Typed data structures shared across pipeline stages."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional


@dataclass(frozen=True)
class VideoInfo:
    duration_s: float
    fps: float
    width: int
    height: int
    frame_count: int
    has_audio: bool

    @property
    def aspect_ratio(self) -> str:
        from math import gcd

        g = gcd(self.width, self.height) or 1
        return f"{self.width // g}:{self.height // g}"

    @property
    def orientation(self) -> str:
        if self.width == self.height:
            return "square"
        return "landscape" if self.width > self.height else "portrait"


@dataclass(frozen=True)
class Shot:
    index: int
    start_frame: int
    end_frame: int  # inclusive
    start_s: float
    end_s: float
    transition_in: str  # "start" | "hard cut" | "dissolve/fade"

    @property
    def duration_s(self) -> float:
        return round(self.end_s - self.start_s, 2)


@dataclass
class CameraMotion:
    label: str
    pan_px_per_s: float = 0.0
    tilt_px_per_s: float = 0.0
    zoom_pct_per_s: float = 0.0
    shake: float = 0.0


@dataclass
class VisualStats:
    palette: list[str] = field(default_factory=list)
    brightness: float = 0.0
    contrast: float = 0.0
    warmth: str = "neutral"
    glint_events: int = 0
    glint_times_s: list[float] = field(default_factory=list)


@dataclass
class ShotMeasurements:
    motion: CameraMotion
    visual: VisualStats
    on_screen_text: list[str]
    frame_times_s: list[float]
    text_overlays: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class AudioInfo:
    transcript: str = ""
    language: Optional[str] = None
    segments: list[dict[str, Any]] = field(default_factory=list)
    tempo_bpm: Optional[float] = None
    energy: str = "unknown"
    available: bool = False


@dataclass
class ShotReport:
    shot: Shot
    measurements: ShotMeasurements
    description: dict[str, Any]
    keyframe_urls: list[str]
    error: Optional[str] = None


@dataclass
class ShotAnalysisResult:
    video: VideoInfo
    audio: AudioInfo
    shots: list[ShotReport]
    recreation_prompt: str
    detector: str
    model: str
    persistent_text: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Progress:
    """Event emitted by the pipeline so a UI can show live status."""

    stage: str  # audio | detect | shots | synthesis
    message: str
    current: int = 0
    total: int = 0
    shot: Optional[dict[str, Any]] = None  # a finished ShotReport as a dict
