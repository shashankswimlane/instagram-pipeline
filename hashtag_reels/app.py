"""FastAPI app: one HTML page plus a small JSON API."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse

import config
from engine import Engine, parse_bucket_document
from graph import GraphClient, GraphError
from pipeline_link import PipelineLink
from store import Store

settings = config.load_settings()
store = Store(config.DATA_DIR / "hashtag_reels.db")
engine = Engine(store, settings, config.DATA_DIR)
link = PipelineLink(store, settings, config.DATA_DIR, engine.log,
                    categories=lambda: store.kv_get("bucket_categories", {}) or {})
engine.on_reels_saved = link.wake
SAMPLE_BUCKET = config.HERE / "bucket.json"


def _seed_sample_bucket() -> None:
    """On a fresh start (or when the saved bucket matches the sample), load the
    25-hashtag catalog sample and its category labels from bucket.json."""
    try:
        tags, cats = parse_bucket_document(SAMPLE_BUCKET.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not tags:
        return
    saved = store.kv_get("bucket", [])
    if not saved:
        engine.save_bucket(tags, cats)
        engine.log("info", f"Loaded sample bucket ({len(tags)} hashtags) from bucket.json")
    elif not store.kv_get("bucket_categories") and saved == tags:
        engine.save_bucket(tags, cats)
        engine.log("info", "Loaded category labels from bucket.json")


@asynccontextmanager
async def lifespan(_app):
    _seed_sample_bucket()
    engine.start_scheduler()
    link.start()
    engine.log("info", f"Server up on port {settings['port']} · Graph base {settings['graph_base']}")
    yield
    link.stop()
    engine.shutdown()


app = FastAPI(title="Hashtag top Reels", lifespan=lifespan)


@app.get("/")
def index():
    return FileResponse(config.STATIC_DIR / "index.html")


def _hide_rejected(run):
    """Rejected Reels are removed: leave them out of run results too."""
    if not run or not run.get("results"):
        return run
    gone = {r["reel_id"] for r in store.pipeline_rows(("rejected",))}
    if not gone:
        return run
    run = {**run, "results": {h: {**x, "reels": [z for z in x.get("reels", []) if z.get("id") not in gone]}
                              for h, x in run["results"].items()}}
    return run


@app.get("/api/state")
def state(after: int = 0):
    run = _hide_rejected(store.latest_run())
    resumable = engine.resumable_run()
    return {
        "status": engine.status(),
        "current_hashtag": engine.current_hashtag,
        "resumable": {"run_id": resumable["id"], "next": resumable["hashtags"][resumable["position"]],
                      "left": len(resumable["hashtags"]) - resumable["position"]} if resumable else None,
        "quota": engine.quota(),
        "bucket": store.kv_get("bucket", []),
        "categories": store.kv_get("bucket_categories", {}),
        "schedule": engine.schedule(),
        "last_scheduled_date": store.kv_get("last_scheduled_date"),
        "run": run,
        "configured": bool(settings["access_token"] and settings["ig_user_id"]),
        "reel_filter": engine.reel_filter(),
        "pipeline": {"url": link.base, "enabled": link.enabled, "reachable": link.reachable},
        "logs": engine.logs_since(after),
    }


@app.get("/api/buckets")
def buckets():
    return store.buckets()


@app.get("/api/runs")
def runs():
    return [_hide_rejected(r) for r in store.recent_runs(20)]


@app.post("/api/validate")
def validate(payload: dict = Body(...)):
    try:
        tags, cats = parse_bucket_document(payload.get("text", ""))
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"hashtags": tags, "categories": cats, **engine.check_bucket(tags)}


@app.get("/api/sample")
def sample():
    try:
        text = SAMPLE_BUCKET.read_text(encoding="utf-8")
        tags, cats = parse_bucket_document(text)
    except (OSError, ValueError) as e:
        raise HTTPException(404, f"bucket.json not readable: {e}")
    return {"text": text, "hashtags": tags, "categories": cats}


@app.post("/api/bucket")
def save_bucket(payload: dict = Body(...)):
    try:
        tags, cats = parse_bucket_document(payload.get("text", ""))
    except Exception as e:
        raise HTTPException(400, str(e))
    check = engine.check_bucket(tags)
    if not check["ok"]:
        raise HTTPException(400, check["warnings"][0])
    engine.save_bucket(tags, cats)
    engine.log("info", f"Bucket saved ({len(tags)} hashtags)")
    return {"hashtags": tags, "categories": cats, **check}


@app.post("/api/run")
def run(payload: dict = Body(default={})):
    tags, cats = None, None
    if payload.get("text") is not None:
        try:
            tags, cats = parse_bucket_document(payload["text"])
        except Exception as e:
            raise HTTPException(400, str(e))
    r = engine.run(tags, trigger="manual", categories=cats)
    return JSONResponse(r, status_code=200 if r["ok"] else 400)


@app.get("/media/{shortcode}.mp4")
def media(shortcode: str):
    """The copy downloaded from Meta's media_url, so the page can preview it
    (Instagram's CDN refuses to play inside other sites)."""
    import re
    if not re.fullmatch(r"[A-Za-z0-9_-]{5,40}", shortcode):
        raise HTTPException(404)
    path = config.DATA_DIR / "videos" / f"{shortcode}.mp4"
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="video/mp4")


@app.post("/api/reels/{shortcode}/approve")
def approve_reel(shortcode: str):
    """Human in the loop: only an approved Reel goes on to 8010/8000 shot detailing."""
    r = link.approve(shortcode)
    return JSONResponse(r, status_code=200 if r["ok"] else 400)


@app.post("/api/reels/{shortcode}/reject")
def reject_reel(shortcode: str):
    r = link.reject(shortcode)
    return JSONResponse(r, status_code=200 if r["ok"] else 400)


@app.post("/api/filter")
def set_filter(payload: dict = Body(...)):
    try:
        return engine.set_reel_filter(int(payload.get("min_likes", 0)), int(payload.get("min_comments", 0)))
    except (TypeError, ValueError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/pause")
def pause():
    return engine.pause()


@app.post("/api/schedule")
def schedule(payload: dict = Body(...)):
    try:
        return engine.set_schedule(bool(payload.get("enabled")), str(payload.get("time", "")))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/test-connection")
def test_connection():
    """Checks the token and IG user. Does NOT call ig_hashtag_search, so it
    costs no hashtag quota."""
    s = settings
    if not s["access_token"] or not s["ig_user_id"]:
        return {"ok": False, "error": "Access token or IG user ID missing in .env"}
    c = GraphClient(s["graph_base"], s["access_token"], s["ig_user_id"], delay=0, log=engine.log, max_retries=1)
    try:
        me = c._get(f"/{s['ig_user_id']}", {"fields": "id,username"}, label="check IG user")
        return {"ok": True, "username": me.get("username"), "id": me.get("id")}
    except GraphError as e:
        return {"ok": False, "error": str(e), "code": e.code}
