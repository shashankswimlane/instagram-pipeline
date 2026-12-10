"""Render one structured shot prompt into the phrasing each video model is documented to respond to.

These are deterministic templates over the same data (no extra LLM calls). Order and brevity follow
public prompting guides: Seedance leads with subject/action and stays short, Runway leads with the camera
move, Veo takes labelled directions including audio, Kling takes a compact shot card.
"""

from __future__ import annotations

from typing import Any


def _clean(parts: list[Any]) -> list[str]:
    return [str(p).strip().rstrip(".") for p in parts if p not in (None, "", [], {}) and str(p).strip()]


def _sentence(parts: list[Any], sep: str = ", ") -> str:
    items = _clean(parts)
    return (sep.join(items) + ".") if items else ""


def _words(*vals: Any) -> str:
    """Join the non-empty values with spaces (never prints 'None')."""
    return " ".join(_clean(list(vals)))


def _grade(s: dict[str, Any]) -> list[Any]:
    """Grade look plus labelled contrast/saturation, so bare words like 'low, medium' never appear."""
    contrast, saturation = _v(s, "color_grade", "contrast"), _v(s, "color_grade", "saturation")
    return [_v(s, "color_grade", "look"), f"{contrast} contrast" if contrast else None, f"{saturation} saturation" if saturation else None]


def _v(d: Any, *path: str) -> Any:
    for k in path:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def _audio_line(sp: dict[str, Any]) -> str:
    a = sp.get("audio") or {}
    music = a.get("music")
    bits = []
    if music:
        tempo = f"~{round(music['tempo_bpm'])} BPM" if music.get("tempo_bpm") else None
        bits.append("music: " + ", ".join(_clean([music.get("energy"), tempo])))
    if a.get("voiceover"):
        bits.append(f'voiceover: "{a["voiceover"]}"')
    return "; ".join(bits)


def _overlay_line(sp: dict[str, Any]) -> str:
    items = [f'"{o["text"]}" ({o["position"]})' for o in sp.get("text_overlays") or []]
    style = next((o.get("style") for o in sp.get("text_overlays") or [] if o.get("style")), None)
    if not items:
        return ""
    return "on-screen text " + ", ".join(items) + (f", {style}" if style and style.lower() != "none" else "")


def seedance(sp: dict[str, Any]) -> str:
    s = sp
    return " ".join(filter(None, [
        _sentence([s.get("subject")]),
        _sentence([s.get("action")]),
        _sentence([_v(s, "scene", "setting"), _v(s, "scene", "time_of_day"), _v(s, "scene", "atmosphere")]),
        _sentence([_words(_v(s, "shot_framing", "size"), _v(s, "shot_framing", "angle")), _v(s, "shot_framing", "lens"),
                   _v(s, "camera", "movement"), _v(s, "camera", "speed")]),
        _sentence([_v(s, "lighting", "key"), _v(s, "lighting", "mood"), _v(s, "lighting", "color_temperature")]),
        _sentence(_grade(s)),
        _overlay_line(s) and _sentence([_overlay_line(s)]),
        ("Constraints: " + "; ".join(_clean(s.get("constraints") or [])) + ".") if s.get("constraints") else "",
    ]))


def veo(sp: dict[str, Any]) -> str:
    s = sp
    lines = [
        ("Subject", _sentence([s.get("subject")])),
        ("Action", _sentence([s.get("action")])),
        ("Scene", _sentence([_v(s, "scene", "setting"), _v(s, "scene", "time_of_day"), _v(s, "scene", "atmosphere")])),
        ("Shot", _sentence([_v(s, "shot_framing", "size"), _v(s, "shot_framing", "angle"), _v(s, "shot_framing", "lens"), _v(s, "shot_framing", "framing")])),
        ("Camera", _sentence([_v(s, "camera", "movement"), _v(s, "camera", "movement_detail"), _v(s, "camera", "speed")])),
        ("Focus", _sentence([_v(s, "focus", "depth_of_field"), _v(s, "focus", "behavior")])),
        ("Lighting", _sentence([_v(s, "lighting", "key"), _v(s, "lighting", "setup"), _v(s, "lighting", "mood"), _v(s, "lighting", "color_temperature")])),
        ("Colour grade", _sentence(_grade(s))),
        ("Audio", _audio_line(s)),
        ("Text", _overlay_line(s)),
        ("Format", ", ".join(_clean([f'{s["duration_s"]}s' if s.get("duration_s") is not None else None, s.get("aspect_ratio"), f'{s["fps"]} fps' if s.get("fps") else None]))),
        ("Avoid", "; ".join(_clean(s.get("constraints") or []))),
    ]
    return "\n".join(f"{k}: {v}" for k, v in lines if v)


def kling(sp: dict[str, Any]) -> str:
    s = sp
    card = _sentence([_v(s, "shot_framing", "size"), _v(s, "shot_framing", "angle"), _v(s, "shot_framing", "lens")])
    return " ".join(filter(None, [
        card,
        _sentence([s.get("subject")]),
        _sentence([s.get("action")]),
        "Camera: " + _sentence([_v(s, "camera", "movement"), _v(s, "camera", "movement_detail")]) if _v(s, "camera", "movement") else "",
        "Light: " + _sentence([_v(s, "lighting", "key"), _v(s, "lighting", "mood")]) if _v(s, "lighting", "key") else "",
        "Grade: " + _sentence([_v(s, "color_grade", "look")]) if _v(s, "color_grade", "look") else "",
        _sentence([_v(s, "scene", "setting"), _v(s, "scene", "atmosphere")]),
        f'{s.get("duration_s")}s.' if s.get("duration_s") is not None else "",
    ]))


def runway(sp: dict[str, Any]) -> str:
    s = sp
    lead = _sentence([_v(s, "camera", "movement"), _v(s, "camera", "speed"), _v(s, "camera", "movement_detail")])
    return " ".join(filter(None, [
        lead,
        _sentence([_words(_v(s, "shot_framing", "size"), _v(s, "shot_framing", "angle")), s.get("subject"), s.get("action")], sep=" — "),
        _sentence([_v(s, "shot_framing", "lens"), _v(s, "focus", "depth_of_field"), _v(s, "focus", "behavior")]),
        _sentence([_v(s, "lighting", "key"), _v(s, "lighting", "color_temperature"), _v(s, "color_grade", "look")]),
        _sentence([_v(s, "scene", "setting"), _v(s, "scene", "atmosphere")]),
    ]))


def render_all(structured_prompt: dict[str, Any]) -> dict[str, str]:
    return {
        "seedance": seedance(structured_prompt),
        "veo": veo(structured_prompt),
        "kling": kling(structured_prompt),
        "runway": runway(structured_prompt),
    }
