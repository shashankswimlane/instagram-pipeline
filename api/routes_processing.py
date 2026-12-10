"""Pause / resume preprocessing.

Pausing is graceful: the running analysis finishes its current step (the shot it is on)
and then waits, holding all of its progress in memory, so Resume continues from exactly
that shot. While paused, no new video starts either (new jobs wait at their first step),
and the Instagram pipeline keeps its queue. The paused flag is saved to disk.
"""
from fastapi import APIRouter, HTTPException

from .routes_instagram import list_reels
from .routes_shots import get_service

router = APIRouter(prefix="/api/processing", tags=["Processing control"])


async def _queue() -> tuple[list[dict], bool]:
    try:
        reels = await list_reels()
    except HTTPException:
        return [], False
    active = [r for r in reels if r.get("status") in ("queued", "processing")]
    # the running reel first, then the waiting ones by their queue number
    active.sort(key=lambda r: (r["status"] != "processing", r.get("queue_pos") or 10**6, r.get("created_at") or ""))
    return active, True


async def _state() -> dict:
    svc = get_service()
    job = svc.active_job()
    waiting, online = await _queue()
    if svc.paused:
        if job is not None and not job.paused:
            state, label = "pausing", "Pausing…"
        else:
            state, label = "paused", "Paused"
    elif job is not None:
        state, label = "running", "Running"
    elif any(not r.get("held") for r in waiting):
        state, label = "running", "Running"
    elif waiting:
        state, label = "idle", "All waiting reels paused"  # the pipeline is between reels
    else:
        state, label = ("completed", "Completed") if svc.last_finished() else ("idle", "Idle")

    out = {"state": state, "label": label, "paused": svc.paused,
           "queue": [{"shortcode": r["shortcode"], "status": r["status"], "position": r.get("queue_pos"),
                      "held": r.get("held", False), "thumb": r.get("thumb"), "message": r.get("message")}
                     for r in waiting],
           "pipeline_online": online, "job": None}
    if job is not None:
        out["job"] = {"job_id": job.id, "video": job.video, "stage": job.stage, "message": job.message,
                      "current": job.current, "total": job.total, "paused": job.paused}
    return out


@router.get("")
async def processing_state():
    return await _state()


@router.post("/pause")
async def pause_processing():
    get_service().pause()
    return await _state()


@router.post("/resume")
async def resume_processing():
    get_service().resume()
    return await _state()
