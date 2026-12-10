"""Shot-level video analysis pipeline.

Detects every shot in a video (TransNetV2), measures each one (camera motion,
palette, glints, OCR, audio), has a vision LLM describe it, and synthesises a
reproducible video-generation prompt.
"""

from .config import Settings
from .models import ShotAnalysisResult
from .pipeline import ShotAnalysisPipeline

__all__ = ["Settings", "ShotAnalysisPipeline", "ShotAnalysisResult"]
