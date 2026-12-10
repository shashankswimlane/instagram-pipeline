"""Runtime configuration for the shot-analysis pipeline."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env_float(name: str, default: float) -> float:
    return float(os.getenv(name, default))


def _env_int(name: str, default: int) -> int:
    return int(os.getenv(name, default))


@dataclass(frozen=True)
class Settings:
    groq_api_key: str
    vision_model: str = "qwen/qwen3.8-27b"
    whisper_model: str = "whisper-large-v3"
    frames_per_shot: int = 3
    frame_max_dim: int = 384  # Groq over-estimates image tokens; 3 frames at this size fit its 7k/min input cap
    jpeg_quality: int = 85
    cut_threshold: float = 0.5
    min_shot_seconds: float = 0.25
    max_shots: int = 40
    ocr_languages: tuple[str, ...] = ("en",)
    llm_temperature: float = 0.2
    shot_max_tokens: int = 1300
    synthesis_max_tokens: int = 3500
    llm_retries: int = 3
    llm_retry_backoff_s: float = 2.0
    request_pause_s: float = 0.5
    synthesis_input_budget: int = 5200  # est. tokens; Groq's input cap is ~7000/min incl. the system prompt
    tokens_per_minute: int = 6000  # stay under Groq's per-minute cap (free tier ~7000)

    @classmethod
    def from_env(cls) -> "Settings":
        key = (os.getenv("GROQ_API_KEY") or "").strip("'\" \t\r\n")
        if not key or key == "your_groq_api_key_here":
            raise ConfigError("GROQ_API_KEY is not configured in the .env file.")
        return cls(
            groq_api_key=key,
            vision_model=os.getenv("GROQ_VISION_MODEL", cls.vision_model),
            whisper_model=os.getenv("GROQ_WHISPER_MODEL", cls.whisper_model),
            frames_per_shot=_env_int("FRAMES_PER_SHOT", cls.frames_per_shot),
            cut_threshold=_env_float("CUT_THRESHOLD", cls.cut_threshold),
            max_shots=_env_int("MAX_SHOTS", cls.max_shots),
            synthesis_max_tokens=_env_int("SYNTHESIS_MAX_TOKENS", cls.synthesis_max_tokens),
            frame_max_dim=_env_int("FRAME_MAX_DIM", cls.frame_max_dim),
            tokens_per_minute=_env_int("GROQ_TOKENS_PER_MINUTE", cls.tokens_per_minute),
        )


class ConfigError(RuntimeError):
    """Raised when required configuration is missing."""
