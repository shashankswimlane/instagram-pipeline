"""Reels that arrive by Instagram DM are processed by the webhook pipeline (port 8010),
which runs them through /api/analyze-shots here. These routes let this UI list those reels
and open each one: the finished result, or the live job while it is still running."""
import json
import os
import re
from pathlib import PurePosixPath

import httpx
from fastapi import APIRouter, HTTPException

from config import UPLOADS_DIR

router = APIRouter(prefix="/api/instagram", tags=["Instagram reels"])

PIPELINE_URL = os.getenv("PIPELINE_URL", "http://127.0.0.1:8010").rstrip("/")
SHORTCODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
KEYFRAME_RE = re.compile(r"^(.*)_shot\d+_f\d+\.jpg$")


async def _get(path: str):
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(f"{PIPELINE_URL}{path}")
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="The Instagram pipeline (port 8010) is not running.")
    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail="Reel not found")
    resp.raise_for_status()
    return resp.json()


def _first_keyframe(result: dict) -> str | None:
    shots = result.get("shots") or []
    urls = (shots[0].get("keyframe_urls") or []) if shots else []
    return urls[len(urls) // 2] if urls else None


def _video_file(stored: str | None, result: dict | None, shortcode: str = "") -> str | None:
    """The uploaded copy of the reel, so the player can show it. Older reels did not
    record it, so rebuild the name from a keyframe (keyframes are named after the upload)."""
    candidates = [stored, (result or {}).get("video_file")]
    kf = _first_keyframe(result or {})
    if kf:
        m = KEYFRAME_RE.match(PurePosixPath(kf).name)
        if m:
            candidates += [f"{m.group(1)}{ext}" for ext in (".mp4", ".mov", ".webm")]
    for name in candidates:
        if name and "/" not in name and "\\" not in name and (UPLOADS_DIR / name).is_file():
            return name
    # last resort: the newest upload named after the reel (uploads are video_<time>_<shortcode>.mp4)
    if shortcode:
        matches = sorted(UPLOADS_DIR.glob(f"video_*_{shortcode}.*"), key=lambda p: p.stat().st_mtime, reverse=True)
        if matches:
            return matches[0].name
    return None


@router.get("/reels")
async def list_reels():
    rows = await _get("/reels?limit=100")
    out = []
    for r in rows:
        thumb = r.get("thumb")
        out.append({
            "shortcode": r["shortcode"],
            "url": r.get("url"),
            "status": r.get("status"),
            "message": r.get("message") or "",
            "created_at": r.get("created_at"),
            "updated_at": r.get("updated_at"),
            "resent_at": r.get("resent_at"),
            "duration": r.get("duration"),
            "shots": r.get("frames") or 0,
            "job_id": r.get("job_id") or None,
            "queue_pos": r.get("queue_pos"),
            "held": bool(r.get("held")),
            "described": r.get("described"),
            "prompt_ok": r.get("prompt_ok"),
            "pending": bool(r.get("pending")) and r.get("status") == "done",
            # "hashtag" = found by the hashtag tool (8020) and approved there; "dm" = sent by DM
            "source": r.get("source") or "dm",
            "buckets": [b for b in (r.get("buckets") or "").split(",") if b],
            "category": r.get("category") or "",
            # pipeline thumbs for old reels point at its own /media; only keyframes are served here
            "thumb": thumb if thumb and thumb.startswith("/static/") else None,
        })
    return out


@router.get("/reels/{shortcode}")
async def get_reel(shortcode: str):
    if not SHORTCODE_RE.match(shortcode):
        raise HTTPException(status_code=400, detail="Bad reel id")
    row = await _get(f"/reels/{shortcode}")
    result = None
    if row.get("result_json"):
        try:
            result = json.loads(row["result_json"])
        except ValueError:
            result = None
    shots_mode = bool(result and result.get("mode") == "shots")
    return {
        "shortcode": shortcode,
        "url": row.get("url"),
        "status": row.get("status"),
        "message": row.get("message") or "",
        "created_at": row.get("created_at"),
        "job_id": row.get("job_id") or None,
        "video_file": _video_file(row.get("video_file"), result if shots_mode else None, shortcode),
        "legacy": bool(result) and not shots_mode,
        "result": result if shots_mode else None,
    }


@router.post("/reels/{shortcode}/retry")
async def retry_reel(shortcode: str):
    if not SHORTCODE_RE.match(shortcode):
        raise HTTPException(status_code=400, detail="Bad reel id")
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(f"{PIPELINE_URL}/reels/{shortcode}/retry")
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="The Instagram pipeline (port 8010) is not running.")
    if resp.status_code >= 400:
        raise HTTPException(status_code=resp.status_code, detail=resp.text[:300])
    return resp.json()


async def _post(path: str, params: dict | None = None):
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(f"{PIPELINE_URL}{path}", params=params)
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="The Instagram pipeline (port 8010) is not running.")
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail")
        except ValueError:
            detail = resp.text[:300]
        raise HTTPException(status_code=resp.status_code, detail=detail or "Request failed")
    return resp.json()


@router.post("/reels/{shortcode}/move")
async def move_reel(shortcode: str, position: int):
    """Renumber a waiting reel (1 = runs next)."""
    if not SHORTCODE_RE.match(shortcode):
        raise HTTPException(status_code=400, detail="Bad reel id")
    return await _post(f"/reels/{shortcode}/move", {"position": position})


@router.post("/reels/{shortcode}/hold")
async def hold_reel(shortcode: str):
    """Pause one waiting reel; the rest of the queue keeps going."""
    if not SHORTCODE_RE.match(shortcode):
        raise HTTPException(status_code=400, detail="Bad reel id")
    return await _post(f"/reels/{shortcode}/hold")


@router.post("/reels/{shortcode}/release")
async def release_reel(shortcode: str):
    if not SHORTCODE_RE.match(shortcode):
        raise HTTPException(status_code=400, detail="Bad reel id")
    return await _post(f"/reels/{shortcode}/release")


@router.get("/delivery")
async def delivery_status():
    """Whether reels sent by DM can reach the pipeline right now (tunnel + Meta webhook)."""
    return await _get("/delivery")


@router.post("/delivery/check")
async def delivery_check():
    try:
        async with httpx.AsyncClient(timeout=120) as client:
            resp = await client.post(f"{PIPELINE_URL}/delivery/check")
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="The Instagram pipeline (port 8010) is not running.")
    resp.raise_for_status()
    return resp.json()
