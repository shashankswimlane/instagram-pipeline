"""Reel categorization: workbook, mood board, bulk and upload-triggered processing.

GET  /moodboard                         live mood board page
GET  /api/catalog/status                queue, counts, recent update log
GET  /api/catalog/moodboard             mood board data (grouped by category)
GET  /api/catalog/reels/{reel_id}       one record (parameters, classification, manual edits)
GET  /api/catalog/workbook              download the workbook
POST /api/catalog/bulk?force=false      categorize every analyzed reel not yet in the workbook (force = redo all)
POST /api/catalog/reels/{reel_id}/recategorize
POST /api/catalog/upload                upload a reel video: analysis, then categorization, then workbook
POST /api/catalog/sync                  re-read manual edits and rewrite the workbook now
"""
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from catalog import get_catalog
from catalog.service import VIDEO_EXT, _safe_id
from config import STATIC_DIR, UPLOADS_DIR

router = APIRouter(tags=["Reel catalog"])


@router.get("/moodboard")
def moodboard_page():
    return FileResponse(STATIC_DIR / "moodboard.html", headers={"Cache-Control": "no-store"})


@router.get("/api/catalog/status")
def catalog_status():
    return get_catalog().status()


@router.get("/api/catalog/moodboard")
def catalog_moodboard():
    return get_catalog().moodboard()


@router.get("/api/catalog/search")
def catalog_search(q: str = "", limit: int = 24):
    """Reels most similar to a free-text query (TF-IDF vector cosine similarity)."""
    return get_catalog().search(q, limit=max(1, min(limit, 100)))


@router.get("/api/catalog/reels/{reel_id}")
def catalog_reel(reel_id: str):
    rec = get_catalog().store.records.get(reel_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="Reel not in the catalog")
    return rec


@router.get("/api/catalog/workbook")
def catalog_workbook():
    svc = get_catalog()
    if not svc.workbook_path.is_file() or svc.workbook_dirty:
        svc.sync_workbook()  # include reels categorized since the last batched write
    if not svc.workbook_path.is_file():
        raise HTTPException(status_code=409, detail="The workbook could not be written yet")
    return FileResponse(svc.workbook_path, filename=svc.workbook_path.name,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.post("/api/catalog/bulk")
def catalog_bulk(force: bool = False):
    queued = get_catalog().bulk(force=force)
    return {"queued": queued, "count": len(queued)}


@router.post("/api/catalog/reels/{reel_id}/recategorize")
def catalog_recategorize(reel_id: str):
    svc = get_catalog()
    queued = svc.bulk(force=True, only={reel_id})
    if not queued and reel_id not in svc.store.records:
        raise HTTPException(status_code=404, detail="No analyzed reel with that id")
    return {"queued": queued}


class BucketChange(BaseModel):
    category: str = ""
    subcategory: str = ""
    notes: str = ""


@router.post("/api/catalog/reels/{reel_id}/bucket")
def catalog_set_bucket(reel_id: str, body: BucketChange):
    """Move a reel to another bucket from the mood board, with the reviewer's reason."""
    try:
        return get_catalog().set_manual(reel_id, body.category, body.subcategory, body.notes)
    except KeyError:
        raise HTTPException(status_code=404, detail="No reel with that id")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class Approval(BaseModel):
    notes: str = ""


@router.post("/api/catalog/reels/{reel_id}/approve")
def catalog_approve(reel_id: str, body: Approval):
    """Confirm a reel's current bucket (and its category, if that is still a proposal)."""
    try:
        return get_catalog().approve(reel_id, body.notes)
    except KeyError:
        raise HTTPException(status_code=404, detail="No reel with that id")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/catalog/sync")
def catalog_sync():
    ok = get_catalog().sync_workbook()
    if not ok:
        raise HTTPException(status_code=423, detail="The workbook is open in Excel; it will be written once it is closed")
    return get_catalog().status()


@router.post("/api/catalog/upload")
async def catalog_upload(file: UploadFile = File(...), upload_status: str = Form("Upcoming"), link: str = Form("")):
    name = Path(file.filename or "reel.mp4").name
    if Path(name).suffix.lower() not in VIDEO_EXT:
        raise HTTPException(status_code=400, detail="Upload a video (.mp4, .mov, .webm, .m4v)")
    if upload_status not in ("Uploaded", "Upcoming"):
        raise HTTPException(status_code=400, detail="upload_status must be Uploaded or Upcoming")
    if link and not link.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="link must be an http(s) URL")
    dest = UPLOADS_DIR / f"video_{datetime.now():%Y%m%d_%H%M%S}_{_safe_id(Path(name).stem)}{Path(name).suffix.lower()}"
    dest.write_bytes(await file.read())
    return get_catalog().add_upload(dest, name, upload_status, link)
