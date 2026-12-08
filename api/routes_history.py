"""One list of every video this UI has seen: reels sent by Instagram DM (from the pipeline)
plus videos uploaded here, newest first, so the left panel can switch between them."""
from fastapi import APIRouter, HTTPException

from . import history
from .routes_instagram import list_reels
from .routes_shots import get_service

router = APIRouter(prefix="/api/videos", tags=["Video history"])


def _live_status(entry: dict) -> dict:
    """An upload marked as processing is only really running if its job is still alive."""
    if entry.get("status") == "processing":
        job = get_service().get(entry.get("job_id") or "")
        if job is None:
            entry = {**entry, "status": "done" if entry.get("shots") else "new",
                     "job_id": None, "error": "The analysis was interrupted by a restart. Press Analyze Shots to run it again."}
        elif job.status not in ("queued", "running"):
            history.on_job_finished(job)
            entry = {**entry, **(history.get(entry["filename"]) or {})}
            entry.pop("result", None)
    return entry


@router.get("")
async def list_videos():
    items, reels_ok = [], True
    try:
        reels = await list_reels()
    except HTTPException:
        reels, reels_ok = [], False
    if reels_ok:
        history.backfill({r["shortcode"] for r in reels})
    for r in reels:
        items.append({**r, "kind": "reel", "id": r["shortcode"], "title": r["shortcode"]})
    for e in history.entries():
        e = _live_status(e)
        items.append({
            "kind": "upload", "id": e["filename"], "title": e.get("original_name") or e["filename"],
            "status": e.get("status"), "message": e.get("error") or "", "created_at": e.get("created_at"),
            "duration": e.get("duration"), "shots": e.get("shots") or 0, "thumb": e.get("thumb"),
            "job_id": e.get("job_id"),
        })
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return {"items": items, "pipeline_online": reels_ok}


@router.get("/upload/{filename}")
async def get_upload(filename: str):
    entry = history.get(filename)
    if entry is None:
        raise HTTPException(status_code=404, detail="Video not found in history")
    result = entry.pop("result", None)
    entry = _live_status(entry)
    if entry.get("status") == "done" and result is None:
        entry = {**entry, **(history.get(filename) or {})}
        result = entry.pop("result", None)
    return {
        "kind": "upload", "shortcode": None, "title": entry.get("original_name") or filename,
        "status": entry.get("status"), "message": entry.get("error") or "",
        "created_at": entry.get("created_at"), "job_id": entry.get("job_id"),
        "video_file": filename, "legacy": False, "result": result,
    }
