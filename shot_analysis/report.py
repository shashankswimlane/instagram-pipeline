"""Plain-markdown rendering of a finished analysis (chat context and export)."""

from __future__ import annotations

from typing import Any


def _fmt(value: Any) -> str:
    return str(value).strip() if value not in (None, "", []) else "-"


def render_markdown(result: dict[str, Any], include_prompt: bool = True) -> str:
    v, a = result["video"], result["audio"]
    lines = [
        "# Shot-by-shot analysis",
        "",
        f"- Duration: {v['duration_s']}s, {v['width']}x{v['height']} ({_fmt(v.get('aspect_ratio'))}), {v['fps']} fps",
        f"- Shots detected: {len(result['shots'])} (detector: {result['detector']})",
    ]
    if a.get("available"):
        lines.append(f"- Audio: {_fmt(a.get('energy'))}, tempo {_fmt(a.get('tempo_bpm'))} BPM, transcript: {_fmt(a.get('transcript'))}")
    if result.get("persistent_text"):
        lines.append(f"- Logos/watermarks on screen throughout: {', '.join(result['persistent_text'])}")
    lines.append("")

    for rep in result["shots"]:
        s, m, d = rep["shot"], rep["measurements"], rep.get("description") or {}
        duration = round(s["end_s"] - s["start_s"], 2)
        lines += [
            f"## Shot {s['index']} ({s['start_s']}s-{s['end_s']}s, {duration}s, {s['transition_in']})",
            f"- Camera: {_fmt(d.get('camera_angle'))}, {_fmt(d.get('camera_distance'))}, {_fmt(d.get('camera_movement'))}; "
            f"measured motion: {m['motion']['label']}; lens {_fmt(d.get('lens_feel'))}",
            f"- Lighting: {_fmt(d.get('lighting_setup'))}; background: {_fmt(d.get('background'))}; focus: {_fmt(d.get('focus'))}",
            f"- Action: {_fmt(d.get('subject_action'))}; effects: {_fmt(d.get('post_effects'))}",
        ]
        j = d.get("product") or d.get("jewellery") or {}
        if j:
            lines.append("- Product: " + "; ".join(_fmt(v) for v in j.values() if _fmt(v) != "-"))
        if m.get("on_screen_text"):
            lines.append(f"- On-screen text: {', '.join(m['on_screen_text'])}")
        lines.append(f"- Summary: {_fmt(d.get('summary') or rep.get('error'))}")
        lines.append("")

    if include_prompt and result.get("recreation_prompt"):
        lines += ["# Director's recreation prompt", "", result["recreation_prompt"]]
    return "\n".join(lines)
