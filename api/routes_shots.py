"""
Shot-level analysis API (ported from the Mac version's app.py into the router layout).

POST /api/analyze-shots            start a background job (or return a cached result)
GET  /api/analyze-shots/{job_id}   poll job progress / result
POST /api/client-log               browser-side log lines for the server log
"""
import logging
import threading
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Form, HTTPException
from pydantic import BaseModel

from config import KEYFRAMES_DIR, RESPONSES_DIR, UPLOADS_DIR
from shot_analysis import Settings, ShotAnalysisPipeline
from shot_analysis.config import ConfigError
from shot_analysis.service import AnalysisService, Busy

from . import history

log = logging.getLogger("routes_shots")
router = APIRouter(prefix="/api", tags=["Shot Analysis"])

_pipeline: Optional[ShotAnalysisPipeline] = None
_service: Optional[AnalysisService] = None
_lock = threading.Lock()


def get_pipeline() -> ShotAnalysisPipeline:
    """Build the shot pipeline once; TransNetV2 and OCR weights load lazily on first use."""
    global _pipeline
    with _lock:
        if _pipeline is None:
            _pipeline = ShotAnalysisPipeline(Settings.from_env(), KEYFRAMES_DIR)
        return _pipeline


def _on_job_finished(job) -> None:
    """Record the result in history, then hand it to the reel catalog for categorization."""
    history.on_job_finished(job)
    from catalog import get_catalog
    get_catalog().on_job_finished(job)


def get_service() -> AnalysisService:
    global _service
    with _lock:
        if _service is None:
            _service = AnalysisService(get_pipeline, RESPONSES_DIR, on_finish=_on_job_finished)
        return _service


@router.post("/analyze-shots")
def start_shot_analysis(
    filename: str = Form(...),
    frames_per_shot: int = Form(3),
    force: bool = Form(False),
    mode: str = Form("full"),
):
    """Start a shot-level analysis job (or return a cached result). Poll GET /api/analyze-shots/{job_id}."""
    video_path = UPLOADS_DIR / Path(filename).name  # strip any directory components
    if not video_path.is_file():
        raise HTTPException(status_code=404, detail="Video file does not exist.")
    log.info("Shot analysis requested: file=%s frames_per_shot=%s force=%s mode=%s", video_path.name, frames_per_shot, force, mode)
    try:
        Settings.from_env()  # fail fast with a clear message if the API key is missing
        mode = mode if mode in ("full", "resume", "restart") else "full"
        job = get_service().submit(video_path, frames_per_shot=frames_per_shot, force=force, mode=mode)
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Busy as exc:
        raise HTTPException(status_code=429, detail=str(exc))
    log.info("Job %s: status=%s cached=%s", job.id, job.status, job.cached)
    if job.status in ("queued", "running") and history.has(job.video):
        history.set_job(job.video, job.id)
        if job.status not in ("queued", "running"):  # finished in the meantime
            history.on_job_finished(job)
    return job.snapshot()


@router.get("/analyze-shots/{job_id}")
def shot_analysis_status(job_id: str):
    job = get_service().get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown job.")
    return job.snapshot()


class ClientLogEntry(BaseModel):
    level: str = "info"
    message: str
    version: Optional[str] = None
    detail: Optional[str] = None


@router.post("/client-log", status_code=204)
async def client_log(entry: ClientLogEntry):
    level = logging.ERROR if entry.level == "error" else logging.INFO
    log.log(level, "[browser %s] %s %s", entry.version or "?", entry.message[:500], (entry.detail or "")[:500])
