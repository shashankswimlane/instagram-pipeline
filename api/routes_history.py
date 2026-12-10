"""One list of every video this UI has seen: reels sent by Instagram DM (from the pipeline)
plus videos uploaded here, newest first, so the left panel can switch between them."""
import logging
import re
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException

from config import KEYFRAMES_DIR, UPLOADS_DIR
from shot_analysis.service import video_sha256

from . import history
from .routes_instagram import PIPELINE_URL, SHORTCODE_RE, list_reels
from .routes_shots import get_service

router = APIRouter(prefix="/api/videos", tags=["Video history"])
logger = logging.getLogger(__name__)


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


# ------------------------------------------------------------------ delete
def _remove_video_files(stems: set[str], uploads: list[Path]) -> int:
    """Delete uploaded copies (and their cached analysis) plus every keyframe of those
    uploads. Returns bytes freed."""
    svc = get_service()
    freed = 0
    for up in uploads:
        try:
            freed += svc.delete_cache(video_sha256(up))
        except OSError:
            pass
    targets = list(uploads)
    if stems:
        for kf in KEYFRAMES_DIR.iterdir():
            if any(kf.name.startswith(stem + "_") for stem in stems):
                targets.append(kf)
    for f in targets:
        try:
            freed += f.stat().st_size
            f.unlink()
        except OSError as exc:
            logger.warning("Could not delete %s: %s", f.name, exc)
    return freed


@router.delete("/reel/{shortcode}")
async def delete_reel(shortcode: str):
    """Delete a reel sent by DM, finished or not: stop it if it is running, remove it from
    the pipeline and remove every file it left here (video copies, keyframes, cache)."""
    if not SHORTCODE_RE.match(shortcode):
        raise HTTPException(status_code=400, detail="Bad reel id")
    svc = get_service()
    marker = f"_{shortcode}."
    svc.cancel_video(marker)  # stop now, even before the pipeline answers
    pipeline_freed, found = 0, True
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.delete(f"{PIPELINE_URL}/reels/{shortcode}")
        if resp.status_code == 404:
            found = False
        elif resp.status_code >= 400:
            raise HTTPException(status_code=resp.status_code, detail=resp.text[:300])
        else:
            pipeline_freed = resp.json().get("freed_bytes", 0)
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="The Instagram pipeline (port 8010) is not running, so the reel can't be deleted right now.")
    sc = re.escape(shortcode)
    video_re = re.compile(rf"^(video_\d{{8}}_\d{{6}}_{sc})\.\w+$")  # uploaded copies of the reel
    frame_re = re.compile(rf"^(video_\d{{8}}_\d{{6}}_{sc})_")  # their keyframes
    uploads = [p for p in UPLOADS_DIR.iterdir() if p.is_file() and video_re.match(p.name)]
    stems = {video_re.match(p.name).group(1) for p in uploads}
    stems |= {frame_re.match(k.name).group(1) for k in KEYFRAMES_DIR.iterdir() if frame_re.match(k.name)}
    freed = pipeline_freed + _remove_video_files(stems, uploads)
    svc.forget_video(marker)
    if not found and not stems:
        raise HTTPException(status_code=404, detail="Reel not found")
    logger.info("Deleted reel %s: %.1f MB freed", shortcode, freed / 1e6)
    return {"ok": True, "freed_mb": round(freed / 1e6, 1)}


@router.delete("/upload/{filename}")
async def delete_upload(filename: str):
    """Delete a video uploaded here, finished or not, with its keyframes and saved result."""
    if "/" in filename or "\\" in filename or filename.startswith("."):
        raise HTTPException(status_code=400, detail="Bad file name")
    if not history.has(filename) and not (UPLOADS_DIR / filename).is_file():
        raise HTTPException(status_code=404, detail="Video not found")
    svc = get_service()
    svc.cancel_video(filename)
    path = UPLOADS_DIR / filename
    stem = Path(filename).stem
    freed = _remove_video_files({stem}, [path] if path.is_file() else [])
    history.remove(filename)
    svc.forget_video(filename)
    logger.info("Deleted upload %s: %.1f MB freed", filename, freed / 1e6)
    return {"ok": True, "freed_mb": round(freed / 1e6, 1)}
