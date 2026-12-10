"""Offline pipeline tests: synthetic video + stub LLM (no network, no Groq quota)."""

from pathlib import Path

import cv2
import numpy as np
import pytest

from shot_analysis.config import Settings
from shot_analysis.errors import RateLimitExhausted
from shot_analysis.llm import TokenBudget
from shot_analysis.ocr import consolidate_text
from shot_analysis.pipeline import ShotAnalysisPipeline
from shot_analysis.shot_detection import HistogramDetector


def make_video(path: Path, colors, frames_per_shot=20, fps=20) -> None:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (160, 90))
    rng = np.random.default_rng(0)
    for color in colors:
        for i in range(frames_per_shot):
            frame = np.full((90, 160, 3), color, np.uint8)
            frame[:] = np.clip(frame + rng.integers(0, 6, frame.shape), 0, 255)
            cv2.rectangle(frame, (10 + i * 3, 30), (40 + i * 3, 60), (255, 255, 255), -1)
            writer.write(frame)
    writer.release()


class StubLLM:
    def __init__(self, fail_after=None):
        self.calls, self.fail_after = 0, fail_after

    def describe_shot(self, *a, **k):
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise RateLimitExhausted("daily quota")
        return {"summary": f"shot {self.calls}", "video_prompt": {"subject": "a silver ring", "action": "rotates slowly",
                "scene": {"setting": "black velvet"}, "shot": {"size": "ECU", "angle": "45-degree", "lens": "100mm macro"},
                "camera": {"movement": "static", "speed": "slow"}, "lighting": {"key": "softbox overhead"},
                "color_grade": {"look": "high contrast"}, "constraints": ["keep ring shape"]}}

    def synthesize(self, payload):
        return f"PROMPT for {payload['video']['shot_count']} shots"


class NoOCR:
    def read_detailed(self, frames, times):
        return [{"text": "TANISHQ", "position": "top-left", "seen_at_s": [round(t, 2) for t in times]}]


@pytest.fixture
def video(tmp_path):
    p = tmp_path / "clip.mp4"
    make_video(p, [(200, 30, 30), (30, 200, 30), (30, 30, 200)])
    return p


def build(tmp_path, llm):
    s = Settings(groq_api_key="x", request_pause_s=0.0, min_shot_seconds=0.25)
    pipe = ShotAnalysisPipeline(
        s, tmp_path / "kf", detector=HistogramDetector(s.min_shot_seconds), llm=llm
    )
    pipe._ocr = NoOCR()
    return pipe


def test_full_run_detects_three_shots_and_dedupes_watermark(tmp_path, video):
    result = build(tmp_path, StubLLM()).run(video)
    assert len(result.shots) == 3
    assert result.recreation_prompt == "PROMPT for 3 shots"
    assert result.persistent_text == ["TANISHQ"]
    assert all(r.measurements.on_screen_text == [] for r in result.shots)
    assert all(len(r.keyframe_urls) == 3 for r in result.shots)
    assert result.warnings == []


def test_quota_exhaustion_keeps_measurements_and_skips_rest(tmp_path, video):
    result = build(tmp_path, StubLLM(fail_after=1)).run(video)
    assert result.shots[0].error is None
    assert "quota" in result.shots[1].error and "Skipped" in result.shots[2].error
    assert result.recreation_prompt == ""
    assert any("quota" in w.lower() for w in result.warnings)
    assert result.shots[1].measurements.visual.palette  # measured data survives


def test_consolidate_text_fuzzy_persistent():
    per_shot = [["TANishq", "Ring A"], ["TATA PRODUCT", "TANISHQ"], ["TANishQ", "Ring A"], ["(ANishq"]]
    cleaned, persistent = consolidate_text(per_shot)
    assert any("anishq" in p.lower() for p in persistent)
    assert cleaned[1] == ["TATA PRODUCT"] or cleaned[1] == []


def test_token_budget_waits_when_window_full():
    now = [0.0]
    slept = []

    def sleep(s):
        slept.append(s)
        now[0] += s

    b = TokenBudget(6000, clock=lambda: now[0], sleep=sleep)
    b.wait_for(3000); b.record(3000)
    b.wait_for(3000); b.record(3000)
    assert slept == []
    b.wait_for(3000)  # window is full -> must wait for the first event to age out
    assert slept and 59 < sum(slept) < 62


def test_structured_prompt_merges_measured_data_and_model_variants(tmp_path, video):
    result = build(tmp_path, StubLLM()).run(video)
    d = result.shots[1].description
    sp = d["structured_prompt"]
    assert sp["transition_in"] == "hard cut" and sp["transition_out"] == "hard cut"
    assert result.shots[2].description["structured_prompt"]["transition_out"] == "end of video"
    assert sp["duration_s"] == result.shots[1].shot.duration_s and sp["aspect_ratio"] == "16:9"
    assert sp["text_overlays"] == []  # the logo was consolidated as a persistent watermark
    assert sp["color_grade"]["palette"] and sp["provenance"]["duration_s"] == "measured"
    assert "no warping" in " ".join(sp["constraints"]) and "keep ring shape" in sp["constraints"]
    assert set(d["model_prompts"]) == {"seedance", "veo", "kling", "runway"}
    assert "a silver ring" in d["model_prompts"]["seedance"] and d["model_prompts"]["veo"].startswith("Subject:")
