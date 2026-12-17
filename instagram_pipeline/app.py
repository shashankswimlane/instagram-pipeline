"""
Instagram Reel -> Inhouse_Video_Generator frame pipeline.

Endpoints
---------
GET  /webhook/instagram   Meta webhook verification handshake
POST /webhook/instagram   Receives Instagram Messaging webhook events
GET  /health              Health check
GET  /reels               List processed reels (SQLite)
GET  /reels/{shortcode}   Detail for one reel

Flow: webhook -> parse ig_reel URL -> dedupe -> yt-dlp download ->
      POST /api/upload-video + /api/analyze-video on Inhouse (port 8000)
"""
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import queue
import threading
import time
from pathlib import Path
from typing import List, Tuple

import requests
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from pydantic import BaseModel

import delivery
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse

BASE = Path(__file__).parent
DATA_DIR = BASE / "data"
DOWNLOAD_DIR = BASE / "downloads"
DATA_DIR.mkdir(exist_ok=True)
DOWNLOAD_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "reels.db"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ig-pipeline")


def load_env() -> None:
    """Minimal .env loader (no external dependency)."""
    env_path = BASE / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def load_token() -> None:
    """Load token exchange result persisted by the OAuth callback (if any)."""
    global ACCESS_TOKEN, IG_USER_ID
    p = BASE / "data" / "ig_token.json"
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            tok = data.get("access_token") or ""
            uid = data.get("ig_user_id") or data.get("user_id") or ""
            if tok:
                ACCESS_TOKEN = tok
            if uid:
                IG_USER_ID = str(uid)
        except Exception:
            pass


def save_token(data: dict) -> None:
    try:
        TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_PATH.write_text(json.dumps(data), encoding="utf-8")
    except Exception as exc:
        log.warning("Could not persist IG token: %s", exc)


load_env()

VERIFY_TOKEN = os.getenv("IG_VERIFY_TOKEN", "change-me")
APP_SECRET = os.getenv("IG_APP_SECRET", "")
ACCESS_TOKEN = os.getenv("IG_ACCESS_TOKEN", "")
IG_USER_ID = os.getenv("IG_USER_ID", "")
TOKEN_PATH = BASE / "data" / "ig_token.json"
load_token()  # persisted token overrides env when present
INHOUSE_BASE_URL = os.getenv("INHOUSE_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
NUM_FRAMES = int(os.getenv("NUM_FRAMES", "12"))
ANALYSIS_MODE = os.getenv("ANALYSIS_MODE", "shots")  # "shots" = Inhouse /api/analyze-shots jobs; "legacy" = /api/analyze-video
FRAMES_PER_SHOT = int(os.getenv("FRAMES_PER_SHOT", "3"))
SHOT_JOB_TIMEOUT_S = int(os.getenv("SHOT_JOB_TIMEOUT_S", "3600"))
SPLIT_MODE = os.getenv("SPLIT_MODE", "shots")  # "shots" = one keyframe per detected shot; "even" = NUM_FRAMES evenly spaced
DRY_RUN = os.getenv("DRY_RUN", "0") == "1"
COOKIES_FILE = os.getenv("IG_COOKIES_FILE", "")
COOKIES_FROM_BROWSER = os.getenv("YTDLP_COOKIES_FROM_BROWSER", "")

REEL_RE = re.compile(r"https?://(?:www\.)?instagram\.com/(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)")

app = FastAPI(title="Instagram Reel -> Inhouse Frame Pipeline", version="1.0.0")


# --------------------------------------------------------------------------- DB
def init_db() -> None:
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reels (
            shortcode   TEXT PRIMARY KEY,
            url         TEXT NOT NULL,
            status      TEXT NOT NULL,
            message     TEXT,
            frames      INTEGER DEFAULT 0,
            result_json TEXT,
            sender_id   TEXT,
            created_at  TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at  TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    # job_id / video_file let the Inhouse UI follow a running job live and play the reel.
    # resent_at: when a reel that was already in the list was DM'd again (shown as a popup on the pages)
    for col in ("job_id", "video_file", "resent_at"):
        try:
            conn.execute(f"ALTER TABLE reels ADD COLUMN {col} TEXT")
        except sqlite3.OperationalError:
            pass  # already there
    # queue_pos orders the waiting reels (the user can renumber them); held=1 keeps one reel
    # waiting while the rest of the queue carries on.
    # source='hashtag' rows come from the hashtag tool (port 8020); buckets = the hashtags
    # they were found under, category = the catalog category of that hashtag.
    for col in ("queue_pos INTEGER", "held INTEGER DEFAULT 0", "source TEXT DEFAULT 'dm'",
                "buckets TEXT", "category TEXT"):
        try:
            conn.execute(f"ALTER TABLE reels ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    conn.commit()
    conn.close()


init_db()


def set_job_info(shortcode: str, **cols: str) -> None:
    conn = sqlite3.connect(DB_PATH)
    for col, val in cols.items():
        if col in ("job_id", "video_file"):
            conn.execute(f"UPDATE reels SET {col}=? WHERE shortcode=?", (val, shortcode))
    conn.commit()
    conn.close()


INTERRUPTED_MSG = "Interrupted by a pipeline restart - press Retry"


def interrupted_reels() -> list[tuple[str, str]]:
    """Reels a previous run left unfinished (or that an older version marked interrupted).
    They go back in the queue: never-analyzed reels first, then the shortest."""
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute(
        "SELECT shortcode, url FROM reels WHERE status IN ('queued','processing') "
        "OR (status='failed' AND message=?) "
        "ORDER BY (result_json IS NOT NULL), frames, created_at", (INTERRUPTED_MSG,)
    ).fetchall()
    conn.execute("UPDATE reels SET queue_pos=0 WHERE status='processing'")  # the interrupted reel goes first again
    conn.execute("UPDATE reels SET status='queued', job_id='', "
                 "message=CASE WHEN COALESCE(held,0)=1 THEN 'Paused in the queue' ELSE 'Waiting in the queue' END "
                 "WHERE status IN ('queued','processing') OR (status='failed' AND message=?)", (INTERRUPTED_MSG,))
    conn.commit()
    conn.close()
    renumber_queue()
    return rows


def queued_order(conn) -> list[str]:
    """Waiting reels in the order they will run: their number first, then the old rule
    (never-analyzed first, then the shortest, then arrival)."""
    return [r[0] for r in conn.execute(
        "SELECT shortcode FROM reels WHERE status='queued' "
        "ORDER BY (COALESCE(source,'dm')='hashtag'), (queue_pos IS NULL), queue_pos, "
        "(result_json IS NOT NULL), frames, created_at"
    ).fetchall()]


def renumber_queue(order: list[str] | None = None) -> None:
    conn = sqlite3.connect(DB_PATH)
    order = order if order is not None else queued_order(conn)
    for i, sc in enumerate(order, 1):
        conn.execute("UPDATE reels SET queue_pos=? WHERE shortcode=?", (i, sc))
    conn.execute("UPDATE reels SET queue_pos=NULL WHERE status!='queued'")
    conn.commit()
    conn.close()


def set_status(shortcode: str, status: str, message: str = "", frames: int = 0,
               result: dict | None = None) -> None:
    conn = sqlite3.connect(DB_PATH)
    if result is None:  # keep the previous analysis visible while a re-run is going (or if it fails)
        conn.execute(
            "UPDATE reels SET status=?, message=?, updated_at=CURRENT_TIMESTAMP WHERE shortcode=?",
            (status, message, shortcode),
        )
    else:
        conn.execute(
            """UPDATE reels SET status=?, message=?, frames=?, result_json=?,
               updated_at=CURRENT_TIMESTAMP WHERE shortcode=?""",
            (status, message, frames, json.dumps(result), shortcode),
        )
    conn.commit()
    conn.close()


# ------------------------------------------------------------------- signatures
def signature_ok(raw_body: bytes, header: str) -> bool:
    if not APP_SECRET:
        log.warning("IG_APP_SECRET not set - skipping signature verification")
        return True
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(APP_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.split("=", 1)[1])


# ------------------------------------------------------------------ parsing
def extract_reels(payload: dict) -> List[Tuple[str, str, str]]:
    """Return unique (shortcode, url, sender_id) tuples found in the payload."""
    found: List[Tuple[str, str, str]] = []

    def walk(node, sender_id: str = "") -> None:
        if isinstance(node, dict):
            sid = node.get("sender", {}).get("id", sender_id) if isinstance(node.get("sender"), dict) else sender_id
            # Explicit reel attachment (type ig_reel / share)
            if node.get("type") in ("ig_reel", "reel", "share"):
                inner = node.get("payload")
                if isinstance(inner, dict):
                    url = inner.get("url") or inner.get("href")
                    if isinstance(url, str):
                        if REEL_RE.search(url):
                            add(url, sid)
                        elif url.startswith("http"):
                            # Real Instagram webhooks send a direct video (CDN) URL plus
                            # reel_video_id instead of an instagram.com/reel/ link.
                            vid = str(inner.get("reel_video_id") or "") or hashlib.sha1(url.encode()).hexdigest()[:16]
                            found.append((f"ig_{vid}", url, sid))
                    return  # payload handled; don't re-walk its url field
            for key, value in node.items():
                if key in ("url", "link", "href") and isinstance(value, str):
                    add(value, sid)
                else:
                    walk(value, sid)
        elif isinstance(node, list):
            for item in node:
                walk(item, sender_id)
        elif isinstance(node, str):
            for match in REEL_RE.finditer(node):
                add(match.group(0), sender_id)

    def add(url: str, sender_id: str) -> None:
        match = REEL_RE.search(url)
        if match:
            found.append((match.group(1), url, sender_id))

    walk(payload)
    seen, unique = set(), []
    for shortcode, url, sender_id in found:
        if shortcode not in seen:
            seen.add(shortcode)
            unique.append((shortcode, url, sender_id))
    return unique


# ------------------------------------------------------------------ processing
def download_reel(url: str, shortcode: str) -> Path:
    out = DOWNLOAD_DIR / f"{shortcode}.mp4"
    if out.exists() and out.stat().st_size > 0:
        return out
    if not REEL_RE.search(url):
        # Direct video file from the webhook payload: plain HTTP download.
        log.info("Downloading direct video for %s", shortcode)
        with requests.get(url, stream=True, timeout=120) as resp:
            resp.raise_for_status()
            tmp = out.with_suffix(".part")
            with open(tmp, "wb") as fh:
                for chunk in resp.iter_content(1 << 20):
                    fh.write(chunk)
            tmp.replace(out)
        return out
    cmd =[sys.executable, "-m", "yt_dlp", "-f", "mp4/best", "--no-playlist",
           "--no-warnings", "-o", str(out), url]
    if COOKIES_FROM_BROWSER:
        cmd += ["--cookies-from-browser", COOKIES_FROM_BROWSER]
    elif COOKIES_FILE and Path(COOKIES_FILE).exists():
        cmd += ["--cookies", COOKIES_FILE]
    log.info("Downloading %s", url)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    if proc.returncode != 0 or not out.exists():
        raise RuntimeError(f"yt-dlp failed: {(proc.stderr or '')[-1500:]}")
    return out


def wait_for_inhouse(timeout: int = 60) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if requests.get(f"{INHOUSE_BASE_URL}/", timeout=5).status_code < 500:
                return
        except requests.RequestException:
            pass
        time.sleep(3)
    raise RuntimeError(f"Frame extractor at {INHOUSE_BASE_URL} is not responding")


def run_inhouse(video: Path, shortcode: str = "") -> dict:
    """Upload + analyse, retrying if the extractor drops the connection."""
    last_exc: Exception | None = None
    for attempt in range(1, 4):
        try:
            wait_for_inhouse()
            if ANALYSIS_MODE == "shots":
                return _run_shot_job(video, shortcode)
            return _run_inhouse_once(video)
        except (requests.ConnectionError, requests.Timeout) as exc:
            last_exc = exc
            log.warning("Inhouse call failed (attempt %d/3): %s", attempt, exc)
            time.sleep(5 * attempt)
    raise RuntimeError(f"Frame extractor failed after 3 attempts: {last_exc}")


def _upload(video: Path) -> str:
    with open(video, "rb") as handle:
        upload = requests.post(
            f"{INHOUSE_BASE_URL}/api/upload-video",
            files={"file": (video.name, handle, "video/mp4")},
            data={"source": "instagram"},  # Inhouse tracks its own uploads separately
            timeout=180,
        )
    upload.raise_for_status()
    return upload.json()["filename"]


def set_progress(shortcode: str, text: str) -> None:
    conn = sqlite3.connect(DB_PATH)
    conn.execute("UPDATE reels SET message=?, updated_at=CURRENT_TIMESTAMP WHERE shortcode=?", (text, shortcode))
    conn.commit()
    conn.close()


RUN_MODE: dict[str, str] = {}  # shortcode -> "resume" | "restart" for the next run (set by retry)

DELETED: set[str] = set()  # reels deleted while the worker had them; it stops at the next check


class ReelDeleted(RuntimeError):
    pass


def _stop_if_deleted(shortcode: str) -> None:
    if shortcode in DELETED:
        raise ReelDeleted(f"Reel {shortcode} was deleted")


def _run_shot_job(video: Path, shortcode: str) -> dict:
    """Shot-level analysis: TransNetV2 cuts, per-shot motion/colour/OCR, Whisper audio,
    Groq per-shot JSON + recreation prompt. Runs as a background job on Inhouse; poll it."""
    _stop_if_deleted(shortcode)
    filename = _upload(video)
    set_job_info(shortcode, video_file=filename, job_id="")
    deadline = time.time() + SHOT_JOB_TIMEOUT_S
    # submit (the extractor allows one job at a time; 429 = busy, wait and retry)
    while True:
        resp = requests.post(f"{INHOUSE_BASE_URL}/api/analyze-shots",
                             data={"filename": filename, "frames_per_shot": str(FRAMES_PER_SHOT),
                                   "mode": RUN_MODE.get(shortcode, "full")}, timeout=120)
        if resp.status_code == 429 and time.time() < deadline:
            set_progress(shortcode, "Waiting: the analyser is busy with another video")
            time.sleep(15)
            continue
        if resp.status_code >= 400:
            raise RuntimeError(f"analyze-shots rejected: {resp.status_code} {resp.text[:500]}")
        job = resp.json()
        break
    job_id = job["job_id"]
    RUN_MODE.pop(shortcode, None)
    set_job_info(shortcode, job_id=job_id)
    log.info("Reel %s: shot job %s started (cached=%s)", shortcode, job_id, job.get("cached"))
    misses = 0
    while job.get("status") not in ("done", "error"):
        _stop_if_deleted(shortcode)
        if time.time() > deadline:
            raise RuntimeError(f"Shot analysis timed out after {SHOT_JOB_TIMEOUT_S // 60} min")
        time.sleep(4)
        try:
            r = requests.get(f"{INHOUSE_BASE_URL}/api/analyze-shots/{job_id}", timeout=30)
            if r.status_code == 404:  # extractor restarted and forgot the job
                raise requests.ConnectionError("shot job lost (extractor restarted)")
            r.raise_for_status()
            job = r.json()
            misses = 0
        except requests.RequestException:
            misses += 1
            if misses >= 5:
                raise
            continue
        stage, cur, tot = job.get("stage", ""), job.get("current", 0), job.get("total", 0)
        if job.get("paused"):
            deadline += 4  # time spent paused does not count towards the timeout
            set_progress(shortcode, f"Paused at {stage}" + (f" ({cur}/{tot} shots done)" if tot else ""))
            continue
        eta = f", ~{job['eta_s']}s left" if job.get("eta_s") else ""
        set_progress(shortcode, f"{stage}: {job.get('message', '')}" + (f" ({cur}/{tot}{eta})" if tot else ""))
    if job["status"] == "error":
        raise RuntimeError(f"Shot analysis failed: {job.get('error')}")
    result = job.get("result") or {}
    result["mode"] = "shots"
    result["job_id"] = job_id
    result["cached"] = job.get("cached", False)
    result["keyframe_count"] = len(result.get("shots") or [])
    result["video_file"] = filename
    return result


def _run_inhouse_once(video: Path) -> dict:
    """Legacy: upload to Inhouse and run its keyframe extraction + single-report analysis."""
    filename = _upload(video)
    analyze = requests.post(
        f"{INHOUSE_BASE_URL}/api/analyze-video",
        data={"filename": filename, "num_frames": str(NUM_FRAMES), "split_mode": SPLIT_MODE},
        timeout=900,
    )
    analyze.raise_for_status()
    return analyze.json()


def notify(text: str) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat = os.getenv("TELEGRAM_CHAT_ID", "")
    if not token or not chat:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": text},
            timeout=15,
        )
    except Exception as exc:  # pragma: no cover - notification is best-effort
        log.warning("Telegram notify failed: %s", exc)


QUEUE_WAKE = threading.Event()  # set whenever the queue changes, so the worker looks again


def next_reel() -> tuple[str, str] | None:
    """The first waiting reel that is not held, by queue number."""
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute(
        "SELECT shortcode, url FROM reels WHERE status='queued' AND COALESCE(held,0)=0 "
        "ORDER BY (COALESCE(source,'dm')='hashtag'), (queue_pos IS NULL), queue_pos, created_at LIMIT 1"
    ).fetchone()
    conn.close()
    return (row[0], row[1]) if row else None


def _reel_worker() -> None:
    """One reel at a time. The order lives in the database (queue_pos), so the user can
    renumber or hold reels while they wait, and the queue survives a restart."""
    while True:
        nxt = next_reel()
        if nxt is None:
            QUEUE_WAKE.wait(5)
            QUEUE_WAKE.clear()
            continue
        shortcode, url = nxt
        try:
            _process_reel(shortcode, url)
        except Exception:  # pragma: no cover - _process_reel already records failures
            log.exception("Worker error on %s", shortcode)
        renumber_queue()


def process_reel(shortcode: str, url: str) -> None:
    """Queue a reel at the end of the line; the worker thread runs them one by one."""
    conn = sqlite3.connect(DB_PATH)
    top = conn.execute("SELECT COALESCE(MAX(queue_pos),0) FROM reels WHERE status='queued' AND shortcode!=?",
                       (shortcode,)).fetchone()[0]
    conn.execute("UPDATE reels SET queue_pos=? WHERE shortcode=? AND status='queued'", (top + 1, shortcode))
    conn.commit()
    conn.close()
    QUEUE_WAKE.set()


@app.on_event("startup")
def _start_worker() -> None:
    for sc, _ in interrupted_reels():
        log.info("Re-queued unfinished reel %s", sc)
    threading.Thread(target=_reel_worker, name="reel-worker", daemon=True).start()
    delivery.start()  # watches the tunnel + Meta webhook address, fixes what it can


def _process_reel(shortcode: str, url: str) -> None:
    log.info("Processing reel %s", shortcode)
    set_status(shortcode, "processing")
    renumber_queue()
    try:
        if DRY_RUN:
            set_status(shortcode, "done", "dry-run (no download)", 0, {"dry_run": True})
            return
        video = download_reel(url, shortcode)
        _stop_if_deleted(shortcode)
        result = run_inhouse(video, shortcode)
        frames = int(result.get("keyframe_count", 0))
        set_status(shortcode, "done", "ok", frames, result)
        notify(f"Reel {shortcode}: {frames} frames extracted")
    except ReelDeleted:
        log.info("Reel %s was deleted while processing; stopped", shortcode)
    except Exception as exc:
        if shortcode in DELETED:
            log.info("Reel %s was deleted while processing; stopped", shortcode)
            return
        log.exception("Reel %s failed", shortcode)
        set_status(shortcode, "failed", str(exc)[:2000])
        notify(f"Reel {shortcode} failed: {str(exc)[:200]}")


# --------------------------------------------------------------------- routes
@app.get("/webhook/instagram")
def verify_webhook(request: Request):
    params = request.query_params
    if params.get("hub.mode") == "subscribe" and params.get("hub.verify_token") == VERIFY_TOKEN:
        log.info("Webhook verification OK")
        return PlainTextResponse(params.get("hub.challenge", ""))
    raise HTTPException(status_code=403, detail="verification failed")


@app.post("/webhook/instagram")
async def receive_webhook(request: Request, background: BackgroundTasks):
    raw = await request.body()
    if not signature_ok(raw, request.headers.get("x-hub-signature-256", "")):
        log.warning("Webhook POST with a bad signature was rejected")
        raise HTTPException(status_code=403, detail="invalid signature")
    try:
        payload = json.loads(raw or b"{}")
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="invalid JSON")

    reels = extract_reels(payload)
    queued: List[str] = []
    if reels:
        conn = sqlite3.connect(DB_PATH)
        for shortcode, url, sender_id in reels:
            cur = conn.execute(
                "INSERT OR IGNORE INTO reels(shortcode,url,status,sender_id) VALUES(?,?,?,?)",
                (shortcode, url, "queued", sender_id),
            )
            if cur.rowcount:
                DELETED.discard(shortcode)
                queued.append(shortcode)
                continue
            # Sent again: never ignore it silently. A failed reel runs again; a finished or
            # waiting one stays as it is, and the list shows it arrived again.
            row = conn.execute("SELECT status FROM reels WHERE shortcode=?", (shortcode,)).fetchone()
            if row and row[0] == "failed":
                conn.execute("UPDATE reels SET status='queued', message='Sent again by DM', job_id='', held=0, "
                             "updated_at=CURRENT_TIMESTAMP WHERE shortcode=?", (shortcode,))
                queued.append(shortcode)
            else:
                conn.execute("UPDATE reels SET updated_at=CURRENT_TIMESTAMP, resent_at=CURRENT_TIMESTAMP WHERE shortcode=?",
                             (shortcode,))
                log.info("Reel %s was sent again (already %s)", shortcode, row[0] if row else "?")
        conn.commit()
        conn.close()

    for shortcode, url, _ in reels:
        if shortcode in queued:
            background.add_task(process_reel, shortcode, url)

    delivery.note_webhook(len(reels))
    log.info("Webhook: found=%d queued=%d", len(reels), len(queued))
    return {"ok": True, "found": len(reels), "queued": queued}


@app.get("/health")
def health():
    return {
        "status": "ok",
        "dry_run": DRY_RUN,
        "inhouse": INHOUSE_BASE_URL,
        "signature_check": bool(APP_SECRET),
        "has_token": bool(ACCESS_TOKEN),
        "ig_user_id": IG_USER_ID,
    }


def local_only(request: Request) -> None:
    """Dashboard/data routes are for this PC only. Requests arriving through the
    Cloudflare or ngrok tunnel carry proxy headers (and a non-loopback Host) - reject them."""
    host = (request.headers.get("host") or "").split(":")[0]
    h = request.headers
    if h.get("cf-connecting-ip") or h.get("cf-ray") or h.get("x-forwarded-for") or h.get("x-forwarded-host") \
            or host not in ("127.0.0.1", "localhost"):
        raise HTTPException(status_code=404, detail="not found")


@app.get("/")
def dashboard(request: Request):
    """The results UI lives in Inhouse (port 8000), which lists these reels itself."""
    local_only(request)
    return RedirectResponse(INHOUSE_BASE_URL.rstrip("/") + "/")


@app.get("/legacy", response_class=HTMLResponse)
def legacy_dashboard(request: Request):
    local_only(request)
    return HTMLResponse((BASE / "static" / "dashboard.html").read_text(encoding="utf-8"))


@app.get("/media/{name}")
def media(name: str, request: Request):
    local_only(request)
    path = (DOWNLOAD_DIR / name).resolve()
    if path.parent != DOWNLOAD_DIR.resolve() or not path.exists():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(path, media_type="video/mp4")


@app.post("/reels/{shortcode}/retry")
def retry_reel(shortcode: str, request: Request, background: BackgroundTasks, mode: str = "full"):
    """mode=resume describes only the shots the last run left without a description;
    mode=restart analyses the reel again from scratch."""
    local_only(request)
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT url,status FROM reels WHERE shortcode=?", (shortcode,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="not found")
    if row[1] in ("queued", "processing"):
        conn.close()
        return {"ok": False, "detail": "already running"}
    if mode in ("resume", "restart"):
        RUN_MODE[shortcode] = mode
    note = {"resume": "Resuming: describing the missing shots", "restart": "Restarting from scratch"}.get(mode, "")
    conn.execute("UPDATE reels SET status='queued', message=?, job_id='', held=0, updated_at=CURRENT_TIMESTAMP WHERE shortcode=?", (note, shortcode))
    conn.commit()
    conn.close()
    background.add_task(process_reel, shortcode, row[0])
    return {"ok": True}


@app.delete("/reels/{shortcode}")
def delete_reel(shortcode: str, request: Request):
    """Remove a reel for good (finished or not): its row and its downloaded video.
    A reel being processed is stopped. The caller (Inhouse) removes its own copies."""
    local_only(request)
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT status, job_id, video_file FROM reels WHERE shortcode=?", (shortcode,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="not found")
    if row[0] == "processing":
        DELETED.add(shortcode)
    conn.execute("DELETE FROM reels WHERE shortcode=?", (shortcode,))
    conn.commit()
    conn.close()
    freed = 0
    for f in DOWNLOAD_DIR.glob(f"{shortcode}.*"):
        try:
            freed += f.stat().st_size
            f.unlink()
        except OSError as exc:
            log.warning("Could not delete %s: %s", f, exc)
    renumber_queue()
    QUEUE_WAKE.set()
    log.info("Deleted reel %s (was %s), freed %.1f MB here", shortcode, row[0], freed / 1e6)
    return {"ok": True, "was": row[0], "job_id": row[1] or None, "video_file": row[2] or None,
            "freed_bytes": freed}


@app.post("/reels/{shortcode}/move")
def move_reel(shortcode: str, request: Request, position: int):
    """Give a waiting reel a new number in the queue (1 = runs next)."""
    local_only(request)
    conn = sqlite3.connect(DB_PATH)
    order = queued_order(conn)
    conn.close()
    if shortcode not in order:
        raise HTTPException(status_code=409, detail="Only reels waiting in the queue can be renumbered.")
    order.remove(shortcode)
    pos = max(1, min(position, len(order) + 1))
    order.insert(pos - 1, shortcode)
    renumber_queue(order)
    QUEUE_WAKE.set()
    return {"ok": True, "order": order}


def _set_held(shortcode: str, held: int) -> dict:
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT status FROM reels WHERE shortcode=?", (shortcode,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="not found")
    if row[0] != "queued":
        conn.close()
        raise HTTPException(status_code=409, detail="Only reels waiting in the queue can be paused one by one.")
    conn.execute("UPDATE reels SET held=?, message=?, updated_at=CURRENT_TIMESTAMP WHERE shortcode=?",
                 (held, "Paused in the queue" if held else "Waiting in the queue", shortcode))
    conn.commit()
    conn.close()
    QUEUE_WAKE.set()
    return {"ok": True, "held": bool(held)}


@app.post("/reels/{shortcode}/hold")
def hold_reel(shortcode: str, request: Request):
    local_only(request)
    return _set_held(shortcode, 1)


@app.post("/reels/{shortcode}/release")
def release_reel(shortcode: str, request: Request):
    local_only(request)
    return _set_held(shortcode, 0)


@app.get("/delivery")
def delivery_status(request: Request):
    """Is Instagram DM delivery working? (tunnel up, Meta pointed at it, app not blocked)"""
    local_only(request)
    return delivery.status()


@app.post("/delivery/check")
def delivery_check(request: Request):
    local_only(request)
    return delivery.run_check()


@app.get("/config")
def ui_config(request: Request):
    local_only(request)
    return {"inhouse": INHOUSE_BASE_URL, "split_mode": SPLIT_MODE, "dry_run": DRY_RUN}


@app.get("/reels")
def list_reels(request: Request, limit: int = 50):
    local_only(request)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT shortcode,url,status,message,frames,result_json,job_id,video_file,queue_pos,held,created_at,updated_at,resent_at,"
        "source,buckets,category "
        "FROM reels WHERE NOT (COALESCE(source,'dm')='hashtag' AND status!='done') "
        "ORDER BY created_at DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    out = []
    for row in rows:
        item = dict(row)
        raw = item.pop("result_json", None)
        item["thumb"], item["duration"] = None, None
        if raw:
            try:
                res = json.loads(raw)
                if res.get("mode") == "shots":
                    shots = res.get("shots") or []
                    urls = (shots[0].get("keyframe_urls") or []) if shots else []
                    item["thumb"] = urls[len(urls) // 2] if urls else None
                    item["duration"] = (res.get("video") or {}).get("duration_s")
                    described = sum(1 for sh in shots if (sh.get("description") or {}).get("summary")
                                    or (sh.get("description") or {}).get("video_prompt"))
                    item["described"] = described
                    item["prompt_ok"] = bool(res.get("recreation_prompt"))
                    item["pending"] = bool(shots) and (described < len(shots) or not res.get("recreation_prompt"))
                else:
                    item["thumb"] = (res.get("keyframes") or [None])[0]
                    item["duration"] = res.get("video_duration")
            except Exception:
                pass
        out.append(item)
    return out


class HashtagReel(BaseModel):
    shortcode: str
    url: str
    bucket: str
    category: str = ""
    video_path: str = ""


@app.post("/reels/enqueue")
def enqueue_hashtag_reel(item: HashtagReel, request: Request):
    """Called by the hashtag tool (8020) for a Reel it fetched with the official Graph API.
    It already downloaded the file from Meta's media_url, so no yt-dlp is needed: the file is
    copied to downloads/<shortcode>.mp4 and the reel joins the queue after any DM reels.
    The reel stays out of GET /reels (and so out of the 8000 list) until it is done."""
    local_only(request)
    if not re.fullmatch(r"[A-Za-z0-9_-]{5,40}", item.shortcode):
        raise HTTPException(status_code=400, detail="bad shortcode")
    if not REEL_RE.search(item.url):
        raise HTTPException(status_code=400, detail="url must be an instagram.com reel/post permalink")
    target = DOWNLOAD_DIR / f"{item.shortcode}.mp4"
    if item.video_path:
        src = Path(item.video_path)
        if src.suffix.lower() != ".mp4" or not src.is_file():
            raise HTTPException(status_code=400, detail="video_path must be an existing .mp4 file")
        if not (target.exists() and target.stat().st_size > 0):
            shutil.copyfile(src, target)
    elif not target.exists():
        raise HTTPException(status_code=400, detail="video_path is required (no scraping fallback)")
    bucket = item.bucket.strip().lstrip("#").lower()
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT status, buckets, COALESCE(source,'dm') FROM reels WHERE shortcode=?",
                       (item.shortcode,)).fetchone()
    queued = False
    if row is None:
        conn.execute("INSERT INTO reels(shortcode,url,status,message,source,buckets,category) "
                     "VALUES(?,?,?,?,?,?,?)",
                     (item.shortcode, item.url, "queued", "Waiting in the queue (from hashtag tool)",
                      "hashtag", bucket, item.category))
        queued = True
    else:
        have = [b for b in (row[1] or "").split(",") if b]
        if bucket and bucket not in have:
            have.append(bucket)
        conn.execute("UPDATE reels SET buckets=?, category=COALESCE(NULLIF(category,''), ?) WHERE shortcode=?",
                     (",".join(have), item.category, item.shortcode))
        if row[0] == "failed" and row[2] == "hashtag":
            conn.execute("UPDATE reels SET status='queued', message='Sent again by the hashtag tool', job_id='', "
                         "held=0, updated_at=CURRENT_TIMESTAMP WHERE shortcode=?", (item.shortcode,))
            queued = True
    conn.commit()
    conn.close()
    if queued:
        DELETED.discard(item.shortcode)
        process_reel(item.shortcode, item.url)
    log.info("Hashtag reel %s (#%s) %s", item.shortcode, bucket, "queued" if queued else "already known")
    return {"ok": True, "queued": queued}


@app.get("/hashtag-reels")
def hashtag_reels_status(request: Request):
    """Status of every reel the hashtag tool sent, including ones still hidden from /reels."""
    local_only(request)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT shortcode,url,status,message,frames,queue_pos,buckets,category,source,updated_at "
        "FROM reels WHERE buckets IS NOT NULL AND buckets!=''"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.get("/reels/{shortcode}")
def get_reel(shortcode: str, request: Request):
    local_only(request)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM reels WHERE shortcode=?", (shortcode,)).fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="not found")
    return dict(row)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="127.0.0.1", port=8010, reload=False)
