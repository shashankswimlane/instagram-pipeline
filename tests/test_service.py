import json
import time
from pathlib import Path

import pytest

from shot_analysis.models import Progress, ShotAnalysisResult, VideoInfo, AudioInfo
from shot_analysis.report import render_markdown
from shot_analysis.service import AnalysisService, Busy


def fake_result(prompt="PROMPT", warnings=None):
    from shot_analysis.models import CameraMotion, Shot, ShotMeasurements, ShotReport, VisualStats

    shot = Shot(1, 0, 24, 0.0, 1.0, "start")
    rep = ShotReport(shot, ShotMeasurements(CameraMotion("static"), VisualStats(palette=["#000000"]), ["LOGO"], [0.5]),
                     {"summary": "a ring", "camera_angle": "macro"}, ["/static/keyframes/a.jpg"])
    return ShotAnalysisResult(VideoInfo(1.0, 25.0, 720, 1280, 25, False), AudioInfo(), [rep], prompt, "stub", "m",
                              warnings=warnings or [])


class FakePipeline:
    def __init__(self, delay=0.0, result=None, boom=None):
        self.delay, self.result, self.boom, self.calls = delay, result or fake_result(), boom, 0

    def run(self, path, frames_per_shot=None, on_progress=None):
        self.calls += 1
        on_progress(Progress("shots", "working", 0, 1))
        time.sleep(self.delay)
        if self.boom:
            raise self.boom
        on_progress(Progress("shots", "done", 1, 1, {"shot": {"index": 1}}))
        return self.result


def wait(job, timeout=5):
    end = time.time() + timeout
    while job.status in ("queued", "running") and time.time() < end:
        time.sleep(0.02)
    return job


@pytest.fixture
def video(tmp_path):
    p = tmp_path / "v.mp4"
    p.write_bytes(b"not really a video")
    return p


def test_job_completes_saves_and_caches(tmp_path, video):
    pipe = FakePipeline()
    svc = AnalysisService(lambda: pipe, tmp_path)
    job = wait(svc.submit(video))
    assert job.status == "done" and job.result["report_markdown"].startswith("# Shot-by-shot")
    assert list(tmp_path.glob("shots_cache_*.json"))

    again = svc.submit(video)  # same bytes -> served from cache, pipeline not run again
    assert again.cached and again.status == "done" and pipe.calls == 1
    forced = wait(svc.submit(video, force=True))
    assert not forced.cached and pipe.calls == 2


def test_incomplete_result_is_not_cached(tmp_path, video):
    svc = AnalysisService(lambda: FakePipeline(result=fake_result(prompt="", warnings=["quota"])), tmp_path)
    assert wait(svc.submit(video)).status == "done"
    assert not list(tmp_path.glob("shots_cache_*.json"))


def test_failure_is_reported_not_raised(tmp_path, video):
    svc = AnalysisService(lambda: FakePipeline(boom=ValueError("bad")), tmp_path)
    job = wait(svc.submit(video))
    assert job.status == "error" and "bad" in job.error


def test_only_one_job_at_a_time(tmp_path, video):
    other = tmp_path / "w.mp4"
    other.write_bytes(b"different")
    svc = AnalysisService(lambda: FakePipeline(delay=0.3), tmp_path)
    first = svc.submit(video)
    assert svc.submit(video).id == first.id  # same video -> attach to the running job
    with pytest.raises(Busy):
        svc.submit(other)
    wait(first)


def test_markdown_lists_every_shot_and_prompt():
    payload = fake_result().to_dict()
    payload["video"]["aspect_ratio"] = "9:16"
    md = render_markdown(payload)
    assert "## Shot 1 (0.0s-1.0s" in md and "LOGO" in md and "PROMPT" in md
