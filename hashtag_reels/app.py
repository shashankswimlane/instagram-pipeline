"""FastAPI app: one HTML page plus a small JSON API."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse

import config
from engine import Engine, parse_bucket
from graph import GraphClient, GraphError
from store import Store

settings = config.load_settings()
store = Store(config.DATA_DIR / "hashtag_reels.db")
engine = Engine(store, settings, config.DATA_DIR)


@asynccontextmanager
async def lifespan(_app):
    engine.start_scheduler()
    engine.log("info", f"Server up on port {settings['port']} · Graph base {settings['graph_base']}")
    yield
    engine.shutdown()


app = FastAPI(title="Hashtag top Reels", lifespan=lifespan)


@app.get("/")
def index():
    return FileResponse(config.STATIC_DIR / "index.html")


@app.get("/api/state")
def state(after: int = 0):
    run = store.latest_run()
    resumable = engine.resumable_run()
    return {
        "status": engine.status(),
        "current_hashtag": engine.current_hashtag,
        "resumable": {"run_id": resumable["id"], "next": resumable["hashtags"][resumable["position"]],
                      "left": len(resumable["hashtags"]) - resumable["position"]} if resumable else None,
        "quota": engine.quota(),
        "bucket": store.kv_get("bucket", []),
        "schedule": engine.schedule(),
        "last_scheduled_date": store.kv_get("last_scheduled_date"),
        "run": run,
        "configured": bool(settings["access_token"] and settings["ig_user_id"]),
        "logs": engine.logs_since(after),
    }


@app.get("/api/buckets")
def buckets():
    return store.buckets()


@app.get("/api/runs")
def runs():
    return store.recent_runs(20)


@app.post("/api/validate")
def validate(payload: dict = Body(...)):
    try:
        tags = parse_bucket(payload.get("text", ""))
    except (ValueError, Exception) as e:
        raise HTTPException(400, str(e))
    return {"hashtags": tags, **engine.check_bucket(tags)}


@app.post("/api/bucket")
def save_bucket(payload: dict = Body(...)):
    try:
        tags = parse_bucket(payload.get("text", ""))
    except Exception as e:
        raise HTTPException(400, str(e))
    check = engine.check_bucket(tags)
    if not check["ok"]:
        raise HTTPException(400, check["warnings"][0])
    store.kv_set("bucket", tags)
    engine.log("info", f"Bucket saved ({len(tags)} hashtags)")
    return {"hashtags": tags, **check}


@app.post("/api/run")
def run(payload: dict = Body(default={})):
    tags = None
    if payload.get("text") is not None:
        try:
            tags = parse_bucket(payload["text"])
        except Exception as e:
            raise HTTPException(400, str(e))
    r = engine.run(tags, trigger="manual")
    return JSONResponse(r, status_code=200 if r["ok"] else 400)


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
