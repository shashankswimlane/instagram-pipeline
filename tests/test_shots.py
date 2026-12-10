import numpy as np

from shot_analysis.llm import parse_json_object
from shot_analysis.models import Shot, VideoInfo
from shot_analysis.pipeline import pick_keyframe_indices
from shot_analysis.shot_detection import boundaries_to_shots

INFO = VideoInfo(duration_s=10.0, fps=10.0, width=1080, height=1920, frame_count=100, has_audio=False)


def scores(n, hits):
    arr = np.zeros(n)
    for i, v in hits.items():
        arr[i] = v
    return arr


def test_hard_cuts_split_into_shots():
    shots = boundaries_to_shots(scores(100, {29: 0.9, 69: 0.95}), INFO, 0.5, 0.25)
    assert [(s.start_frame, s.end_frame) for s in shots] == [(0, 29), (30, 69), (70, 99)]
    assert [s.transition_in for s in shots] == ["start", "hard cut", "hard cut"]
    assert shots[0].start_s == 0.0 and shots[-1].end_s == 10.0


def test_wide_run_is_dissolve():
    hits = {i: 0.8 for i in range(40, 48)}
    shots = boundaries_to_shots(scores(100, hits), INFO, 0.5, 0.25)
    assert len(shots) == 2 and shots[1].transition_in == "dissolve/fade"


def test_flicker_shorter_than_min_shot_is_ignored():
    shots = boundaries_to_shots(scores(100, {29: 0.9, 30: 0.0, 31: 0.9}), INFO, 0.5, 1.0)
    assert len(shots) == 2


def test_no_cuts_gives_single_shot():
    shots = boundaries_to_shots(np.zeros(100), INFO, 0.5, 0.25)
    assert len(shots) == 1 and shots[0].end_frame == 99


def test_keyframes_distinct_and_inside_shot():
    shot = Shot(1, 10, 19, 1.0, 2.0, "start")
    idx = pick_keyframe_indices(shot, 3)
    assert idx == sorted(set(idx)) and all(10 <= i <= 19 for i in idx)
    one_frame = Shot(2, 5, 5, 0.5, 0.6, "hard cut")
    assert pick_keyframe_indices(one_frame, 3) == [5]


def test_parse_json_variants():
    assert parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_object('<think>hmm {x}</think> Sure: {"a": {"b": 2}} done') == {"a": {"b": 2}}


def test_parse_json_rejects_garbage():
    import pytest

    with pytest.raises(ValueError):
        parse_json_object("no json here")


def test_fit_payload_shrinks_to_budget_and_keeps_core_fields():
    import json

    from shot_analysis.llm import fit_payload

    shots = [
        {
            "shot": i, "start_s": i, "end_s": i + 1, "duration_s": 1.0, "transition_in": "hard cut",
            "measured": {"camera_motion": "static", "palette": ["#111111"] * 5, "brightness": 0.5, "contrast": 0.2,
                         "colour_temperature": "warm", "glint_events": 0, "on_screen_text": []},
            "description": {"summary": "x" * 600},
        }
        for i in range(14)
    ]
    payload = {"video": {"shot_count": 14}, "shots": shots}
    out = fit_payload(payload, 2500)
    parsed = json.loads(out)
    assert len(out) // 4 <= 2500
    assert len(parsed["shots"]) == 14 and parsed["shots"][0]["transition_in"] == "hard cut"
    assert "brightness" not in parsed["shots"][0]["measured"]
