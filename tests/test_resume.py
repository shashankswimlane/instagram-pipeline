"""Resume continues an unfinished analysis: only shots without a description go to the LLM."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import cv2

from shot_analysis.pipeline import ShotAnalysisPipeline, completeness


class FakeLLM:
    def __init__(self):
        self.described = []
        self.truncated = False

    def describe_shot(self, shot, b64, times, measurements, transcript, info):
        self.described.append(shot.index)
        return {"summary": f"shot {shot.index}", "subject": "x"}

    def synthesize(self, payload):
        return "FINAL PROMPT"


def _shot(i, described):
    return {"shot": {"index": i, "start_frame": i * 30, "end_frame": i * 30 + 29, "start_s": i * 1.0,
                     "end_s": i * 1.0 + 1, "transition_in": "hard cut"},
            "measurements": {"motion": {"label": "static"}, "visual": {"palette": ["#000000"]},
                             "on_screen_text": [], "frame_times_s": [i + 0.5], "text_overlays": []},
            "description": {"summary": "done before"} if described else {},
            "keyframe_urls": [f"/static/keyframes/v_shot{i:02d}_f1.jpg"],
            "error": None if described else "Skipped: LLM quota exhausted."}


def test_resume_describes_only_missing_shots(tmp_path, monkeypatch):
    import shot_analysis.pipeline as pl
    monkeypatch.setattr(pl, "build_synthesis_payload", lambda *a, **k: {})
    monkeypatch.setattr(pl, "build_structured_prompt", lambda *a, **k: {})
    monkeypatch.setattr(pl, "render_all", lambda sp: {})
    for i in range(3):
        cv2.imwrite(str(tmp_path / f"v_shot{i:02d}_f1.jpg"), np.zeros((40, 40, 3), np.uint8))
    p = ShotAnalysisPipeline.__new__(ShotAnalysisPipeline)
    p._s = SimpleNamespace(frame_max_dim=64, jpeg_quality=70, request_pause_s=0, vision_model="m")
    p._keyframes_dir, p._frames_per_shot, p._quota_exhausted = tmp_path, 1, False
    p._llm, p._detector = FakeLLM(), SimpleNamespace(name="det")
    previous = {"video": {"duration_s": 3, "fps": 30, "width": 40, "height": 40, "frame_count": 90, "has_audio": False,
                          "aspect_ratio": "1:1", "orientation": "square"},
                "audio": {}, "shots": [_shot(0, True), _shot(1, False), _shot(2, False)],
                "recreation_prompt": "", "persistent_text": [], "warnings": ["quota"]}
    assert completeness(previous)["pending"] is True

    result = p.resume(Path("missing.mp4"), previous).to_dict()
    assert p._llm.described == [1, 2]                       # shot 0 kept, not re-described
    assert result["shots"][0]["description"]["summary"] == "done before"
    assert result["recreation_prompt"] == "FINAL PROMPT" and not result["warnings"]
    assert completeness(result) == {"described": 3, "shots": 3, "prompt": True, "pending": False}


def test_job_keeps_one_entry_per_shot_in_film_order():
    """A resumed job reports kept shots first and fills gaps later; the list must never repeat a shot."""
    from shot_analysis.models import Progress
    from shot_analysis.service import Job

    job = Job(id="j", video="v.mp4", sha="s")
    rep = lambda i, text="": {"shot": {"index": i}, "description": {"summary": text} if text else {}}
    for i in (1, 2, 3, 4, 5, 7, 8):          # kept shots (6 is missing)
        job.apply(Progress("shots", "kept", 0, 8, rep(i, "old")))
    job.apply(Progress("shots", "filled", 8, 8, rep(6, "new")))
    job.apply(Progress("shots", "again", 8, 8, rep(7, "newer")))   # a repeated report replaces, not duplicates
    assert [s["shot"]["index"] for s in job.shots] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert job.shots[6]["description"]["summary"] == "newer"


def test_full_run_continues_an_unfinished_result(tmp_path, monkeypatch):
    """A plain (full) run of a video that has a saved unfinished result must resume it, not start over."""
    import shot_analysis.service as svc_mod

    svc = svc_mod.AnalysisService.__new__(svc_mod.AnalysisService)
    svc._lock = __import__("threading").Lock()
    svc._jobs = {}
    seen = {}
    monkeypatch.setattr(svc_mod, "video_sha256", lambda p: "abc")
    svc.load_partial = lambda sha: {"shots": [{"shot": {"index": 1}, "description": {"summary": "kept"}}]}
    svc._load_cache = lambda sha: None
    svc._evict = lambda: None
    svc._run = lambda job, path, fps, previous: seen.update(mode=job.mode, previous=previous)
    monkeypatch.setattr(svc_mod.threading, "Thread", lambda target, args, daemon: type("T", (), {"start": lambda self: target(*args)})())
    job = svc.submit(tmp_path / "v.mp4")
    assert job.mode == "resume" and seen["previous"]["shots"][0]["description"]["summary"] == "kept"
