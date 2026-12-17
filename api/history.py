"""A lasting record of every video uploaded in this UI, with its latest shot analysis,
so the left-hand panel can switch between them at any time (reels sent by Instagram DM
are tracked by the webhook pipeline and merged in by routes_instagram)."""
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from config import RESPONSES_DIR, UPLOADS_DIR

HISTORY_PATH = RESPONSES_DIR / "history.json"
RESULTS_DIR = RESPONSES_DIR / "history"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)
_lock = threading.Lock()
_UPLOAD_RE = re.compile(r"^video_(\d{8}_\d{6})_(.+)$")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _load() -> dict[str, dict[str, Any]]:
    if not HISTORY_PATH.is_file():
        return {}
    try:
        return json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write(data: dict[str, dict[str, Any]]) -> None:
    tmp = HISTORY_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(HISTORY_PATH)


def _result_path(filename: str) -> Path:
    return RESULTS_DIR / f"{filename}.json"


def add_upload(filename: str, original_name: str, size_mb: float, duration_s: float) -> None:
    with _lock:
        data = _load()
        data[filename] = {
            "filename": filename, "original_name": original_name, "size_mb": size_mb,
            "duration": duration_s, "created_at": _now(), "status": "new",
            "job_id": None, "shots": 0, "thumb": None, "error": None,
        }
        _write(data)


def has(filename: str) -> bool:
    with _lock:
        return filename in _load()


def set_job(filename: str, job_id: str) -> None:
    with _lock:
        data = _load()
        if filename in data:
            data[filename].update(job_id=job_id, status="processing", error=None)
            _write(data)


def set_result(filename: str, result: dict[str, Any]) -> None:
    shots = result.get("shots") or []
    urls = (shots[0].get("keyframe_urls") or []) if shots else []
    _result_path(filename).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    with _lock:
        data = _load()
        if filename in data:
            data[filename].update(
                status="done", shots=len(shots), error=None, **_completeness(result),
                thumb=urls[len(urls) // 2] if urls else data[filename].get("thumb"),
                duration=(result.get("video") or {}).get("duration_s") or data[filename].get("duration"),
                analyzed_at=_now(),
            )
            _write(data)


def _completeness(result: dict[str, Any]) -> dict[str, Any]:
    from shot_analysis.pipeline import completeness
    c = completeness(result)
    return {"described": c["described"], "prompt_ok": c["prompt"], "pending": c["pending"]}


def ensure_completeness(entry: dict[str, Any]) -> dict[str, Any]:
    """Entries saved before completeness was tracked: work it out once from the saved result."""
    if entry.get("status") != "done" or "pending" in entry:
        return entry
    path = _result_path(entry["filename"])
    if not path.is_file():
        return entry
    try:
        extra = _completeness(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return entry
    with _lock:
        data = _load()
        if entry["filename"] in data:
            data[entry["filename"]].update(extra)
            _write(data)
    return {**entry, **extra}


def set_error(filename: str, error: str) -> None:
    with _lock:
        data = _load()
        if filename in data:
            # keep an earlier good result visible; only flag the failed re-run
            prev_ok = _result_path(filename).is_file()
            data[filename].update(status="done" if prev_ok else "failed", error=error[:1000])
            _write(data)


def on_job_finished(job: Any) -> None:
    """AnalysisService callback: persist the outcome of every job on a tracked video."""
    if not has(job.video):
        return
    if job.status == "done" and job.result:
        set_result(job.video, job.result)
    elif job.status == "error":
        set_error(job.video, job.error or "Analysis failed")


def entries() -> list[dict[str, Any]]:
    with _lock:
        data = _load()
    return [e for e in data.values() if (UPLOADS_DIR / e["filename"]).is_file()]


def get(filename: str) -> Optional[dict[str, Any]]:
    with _lock:
        entry = _load().get(filename)
    if entry is None:
        return None
    entry = dict(entry)
    path = _result_path(filename)
    entry["result"] = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    return entry


def backfill(reel_shortcodes: set[str]) -> None:
    """One-off: list uploads made before history existed (one row per distinct video)."""
    with _lock:
        data = _load()
        if data.get("__backfilled__"):
            return
        seen: set[tuple[str, int]] = set()
        files = sorted(UPLOADS_DIR.glob("video_*"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files:
            m = _UPLOAD_RE.match(path.name)
            if not m or path.name in data:
                continue
            original = m.group(2)
            if Path(original).stem in reel_shortcodes:  # Instagram reels come from the pipeline
                continue
            key = (original, path.stat().st_size)
            if key in seen:
                continue
            seen.add(key)
            stamp = datetime.strptime(m.group(1), "%Y%m%d_%H%M%S").astimezone(timezone.utc)
            data[path.name] = {
                "filename": path.name, "original_name": original,
                "size_mb": round(path.stat().st_size / (1024 * 1024), 2), "duration": None,
                "created_at": stamp.strftime("%Y-%m-%d %H:%M:%S"), "status": "new",
                "job_id": None, "shots": 0, "thumb": None, "error": None,
            }
        data["__backfilled__"] = {"filename": "", "created_at": _now()}
        _write(data)


def remove(filename: str) -> None:
    """Forget an upload and its saved result (the files themselves are removed by the caller)."""
    with _lock:
        data = _load()
        if data.pop(filename, None) is not None:
            _write(data)
    try:
        _result_path(filename).unlink()
    except OSError:
        pass
