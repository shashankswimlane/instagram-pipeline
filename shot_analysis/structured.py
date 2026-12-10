"""Merge the vision model's creative description with measured facts into one generation-ready prompt.

Every top-level field carries a provenance tag so the user can tell what was measured from the video,
what the vision model estimated, and what is a rule-based default.
"""

from __future__ import annotations

from typing import Any, Optional

from .models import AudioInfo, ShotReport, VideoInfo
from .ocr import matches_any

MEASURED, AI, DEFAULT = "measured", "ai_estimate", "default"

# Compat: flat keys older code (UI cards, report, synthesis) reads, derived from video_prompt.
_FLAT_FROM_VP = {
    "camera_angle": ("shot", "angle"),
    "camera_distance": ("shot", "size"),
    "camera_movement": ("camera", "movement"),
    "lens_feel": ("shot", "lens"),
    "lighting_setup": ("lighting", "setup"),
    "background": ("scene", "setting"),
    "focus": ("focus", "depth_of_field"),
}


def _get(d: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(d, dict):
            return None
        d = d.get(key)
    return d


def add_flat_fields(description: dict[str, Any]) -> dict[str, Any]:
    """Derive the flat description keys from ``video_prompt`` (never overwriting existing ones)."""
    vp = description.get("video_prompt")
    if not isinstance(vp, dict):
        return description
    for flat, path in _FLAT_FROM_VP.items():
        value = _get(vp, *path)
        if flat == "lighting_setup" and not value:
            value = _get(vp, "lighting", "key")
        if value:
            description.setdefault(flat, value)
    description.setdefault("subject_action", vp.get("action"))
    description.setdefault("post_effects", vp.get("post_effects"))
    return description


def baseline_constraints(has_overlay_text: bool) -> list[str]:
    rules = ["no warping, morphing or flickering of the subject", "keep the subject's appearance consistent for the whole shot"]
    if has_overlay_text:
        rules.append("render any on-screen text exactly as written, with no distortion")
    return rules


def build_structured_prompt(
    report: ShotReport,
    next_transition: Optional[str],
    info: VideoInfo,
    audio: AudioInfo,
    voiceover: str,
    persistent_text: list[str],
) -> dict[str, Any]:
    vp = report.description.get("video_prompt") or {}
    shot, m = report.shot, report.measurements
    overlays = [
        {"text": o["text"], "position": o["position"], "seen_at_s": o["seen_at_s"], "style": vp.get("text_overlay_style")}
        for o in m.text_overlays
        if not matches_any(o["text"], persistent_text)
    ]

    camera = dict(vp.get("camera") or {})
    camera["measured_motion"] = m.motion.label
    camera["measured"] = {
        "pan_px_per_s": m.motion.pan_px_per_s,
        "tilt_px_per_s": m.motion.tilt_px_per_s,
        "zoom_pct_per_s": m.motion.zoom_pct_per_s,
    }
    lighting = dict(vp.get("lighting") or {})
    lighting["measured"] = {"colour_temperature": m.visual.warmth, "brightness": m.visual.brightness}
    grade = dict(vp.get("color_grade") or {})
    grade["palette"] = m.visual.palette
    grade["measured_contrast"] = m.visual.contrast
    constraints = list(vp.get("constraints") or []) + baseline_constraints(bool(overlays))

    has_music = audio.available and audio.energy not in ("silent / near-silent", "silent")
    sp: dict[str, Any] = {
        "shot": shot.index,
        "subject": vp.get("subject"),
        "action": vp.get("action"),
        "scene": vp.get("scene"),
        "shot_framing": vp.get("shot"),
        "camera": camera,
        "focus": vp.get("focus"),
        "lighting": lighting,
        "color_grade": grade,
        "pacing": vp.get("pacing"),
        "post_effects": vp.get("post_effects"),
        "effects_measured": {"glint_events": m.visual.glint_events, "glint_times_s": m.visual.glint_times_s},
        "audio": {
            "music": {"energy": audio.energy, "tempo_bpm": audio.tempo_bpm} if has_music else None,
            "voiceover": voiceover or None,
            "sound_effects": None,  # not detectable from the track
        },
        "text_overlays": overlays,
        "transition_in": shot.transition_in,
        "transition_out": next_transition or "end of video",
        "start_s": shot.start_s,
        "end_s": shot.end_s,
        "duration_s": shot.duration_s,
        "aspect_ratio": info.aspect_ratio,
        "fps": info.fps,
        "resolution": f"{info.width}x{info.height}",
        "reference_frames": [
            {"time_s": t, "url": u} for t, u in zip(m.frame_times_s, report.keyframe_urls)
        ],
        "constraints": constraints,
    }
    sp["provenance"] = {
        key: tag
        for key, tag in {
            "subject": AI, "action": AI, "scene": AI, "shot_framing": AI, "focus": AI, "pacing": AI,
            "post_effects": AI, "camera": MEASURED, "lighting": AI, "color_grade": MEASURED,
            "effects_measured": MEASURED, "audio": MEASURED, "text_overlays": MEASURED,
            "transition_in": MEASURED, "transition_out": MEASURED, "start_s": MEASURED, "end_s": MEASURED,
            "duration_s": MEASURED, "aspect_ratio": MEASURED, "fps": MEASURED, "resolution": MEASURED,
            "reference_frames": MEASURED, "constraints": DEFAULT,
        }.items()
    }
    # Mixed fields: say which sub-parts are which, rather than over-claiming one tag.
    sp["provenance"]["camera"] = "measured motion label + AI estimate of speed/detail"
    sp["provenance"]["lighting"] = "AI estimate + measured colour temperature/brightness"
    sp["provenance"]["color_grade"] = "measured palette/contrast + AI estimate of look"
    sp["provenance"]["constraints"] = "AI estimate + rule-based defaults"
    return sp
