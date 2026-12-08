from shot_analysis.model_prompts import render_all
from shot_analysis.ocr import matches_any, screen_position
from shot_analysis.structured import add_flat_fields


def test_screen_position_grid():
    assert screen_position(0.5, 0.5) == "center"
    assert screen_position(0.1, 0.9) == "bottom-left"
    assert screen_position(0.9, 0.1) == "top-right"
    assert screen_position(0.5, 0.9) == "bottom-center"


def test_add_flat_fields_never_overwrites():
    d = {"camera_angle": "kept", "video_prompt": {"shot": {"angle": "low", "size": "CU"}, "action": "walks",
                                                  "lighting": {"key": "sun"}, "scene": {"setting": "street"}}}
    out = add_flat_fields(d)
    assert out["camera_angle"] == "kept" and out["camera_distance"] == "CU"
    assert out["lighting_setup"] == "sun" and out["background"] == "street" and out["subject_action"] == "walks"


def test_model_prompts_handle_missing_fields():
    sp = {"subject": "a red dress", "action": "twirls", "camera": {"movement": "orbit"}, "duration_s": 1.2,
          "aspect_ratio": "9:16", "fps": 25, "constraints": ["no flicker"],
          "audio": {"music": {"energy": "calm", "tempo_bpm": 90.4}, "voiceover": None},
          "text_overlays": [{"text": "SALE", "position": "top-center", "style": "bold white"}]}
    out = render_all(sp)
    assert out["runway"].startswith("orbit") and "a red dress" in out["runway"]
    assert "Audio: music: calm, ~90 BPM" in out["veo"] and "Avoid: no flicker" in out["veo"]
    assert "SALE" in out["seedance"] and "Constraints: no flicker" in out["seedance"]
    assert all(out.values()) and not any("None" in v for v in out.values())


def test_matches_any_is_fuzzy():
    assert matches_any("TANishQ", ["TANishq"]) and not matches_any("Ring", ["TANishq"])
