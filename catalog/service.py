"""Glue: finds reels, runs the engine one at a time, keeps the workbook and mood board current.

Triggers
- After every shot analysis (on_job_finished, wired into AnalysisService): new DM'd reels and
  web-app uploads are categorized automatically.
- Bulk: categorize every analyzed reel that has no record yet (or all of them with force).
- Upload-triggered: POST a video (or drop it in reel_catalog/inbox/); it is analyzed, then categorized.
- Scheduled sweep: every few minutes, picks up anything missed and retries a locked workbook.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from . import workbook as wbk
from .engine import CategorizationEngine, finalize
from .store import CatalogStore, now

log = logging.getLogger("catalog.service")

VIDEO_EXT = {".mp4", ".mov", ".webm", ".m4v"}
UPLOAD_RE = re.compile(r"^video_\d{8}_\d{6}_(.+)\.[A-Za-z0-9]+$")
WORKBOOK_NAME = "Reel_Categorization.xlsx"
MIN_MATCH = float(os.getenv("CATALOG_MIN_MATCH", "0.6"))  # search hits below 60% match are not shown


def _utc_to_local(stamp: str | None) -> str:
    if not stamp:
        return now()
    try:
        dt = datetime.strptime(stamp[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return stamp


def _safe_id(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_")[:40] or "reel"


def _source_of(rec: dict[str, Any]) -> str:
    """Where the reel came from: 'Instagram DM', 'Inbox folder' or 'Upload'."""
    src = (rec.get("source") or "").strip()
    if src:
        return src
    link = rec.get("link") or ""
    return "Instagram DM" if "instagram.com/reel/" in link else "Upload"


def _representative(result: dict[str, Any]) -> tuple[Optional[str], list[str]]:
    shots = result.get("shots") or []
    frames = []
    for s in shots:
        urls = s.get("keyframe_urls") or []
        if urls:
            frames.append(urls[len(urls) // 2])
    if not frames:
        return None, []
    longest = max((s for s in shots if s.get("keyframe_urls")),
                  key=lambda s: (s.get("shot") or {}).get("end_s", 0) - (s.get("shot") or {}).get("start_s", 0))
    urls = longest["keyframe_urls"]
    step = max(1, len(frames) // 4)
    return urls[len(urls) // 2], frames[::step][:4]


class CatalogService:
    def __init__(self, root: Path, static_dir: Path, uploads_dir: Path, reels_db: Path, api_key: str,
                 analysis: Callable[[], Any], history: Any, base_url: str = "http://127.0.0.1:8000") -> None:
        self.dir = root
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "inbox").mkdir(exist_ok=True)
        (self.dir / "backups").mkdir(exist_ok=True)
        self.workbook_path = self.dir / WORKBOOK_NAME
        self.store = CatalogStore(self.dir / "catalog.json")
        self.static_dir, self.uploads_dir, self.reels_db = static_dir, uploads_dir, reels_db
        self.base_url = base_url
        self._api_key = api_key
        self._engine: Optional[CategorizationEngine] = None
        self._analysis, self._history = analysis, history
        self._queue: deque[dict[str, Any]] = deque()
        self._wake = threading.Event()
        self._wb_lock = threading.Lock()
        self._wake_uploads = threading.Event()
        self.current: Optional[str] = None
        self.workbook_pending = False   # a write failed because Excel has the file open
        self.workbook_dirty = False     # records changed since the last write (writes are batched)
        self._last_write = 0.0
        self.batch_s = float(os.getenv("CATALOG_WB_BATCH_S", "120"))
        self.store.data.setdefault("pending_uploads", {})
        self.store.data.setdefault("inbox_seen", {})
        self._started = False

    # ----------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._started:
            return
        self._started = True
        threading.Thread(target=self._worker, name="catalog-worker", daemon=True).start()
        threading.Thread(target=self._sweeper, name="catalog-sweep", daemon=True).start()
        threading.Thread(target=self._warm_search, name="catalog-search-warm", daemon=True).start()
        threading.Thread(target=self._uploader, name="catalog-uploads", daemon=True).start()

    def engine(self) -> CategorizationEngine:
        if self._engine is None:
            self._engine = CategorizationEngine(self._api_key, self.static_dir)
        return self._engine

    # ------------------------------------------------------------------- sources
    def _ig_rows(self) -> list[sqlite3.Row]:
        if not self.reels_db.is_file():
            return []
        conn = sqlite3.connect(f"file:{self.reels_db.as_posix()}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute("SELECT * FROM reels").fetchall()
        finally:
            conn.close()

    def _ig_meta(self, row: sqlite3.Row) -> dict[str, Any]:
        return {"rid": row["shortcode"], "link": row["url"], "source": "Instagram DM", "upload_status": "Uploaded",
                "date_added": _utc_to_local(row["created_at"]), "video_file": row["video_file"] if "video_file" in row.keys() else None}

    def _upload_meta(self, filename: str, entry: Optional[dict[str, Any]]) -> dict[str, Any]:
        pending = self.store.data["pending_uploads"].get(filename) or {}
        original = (entry or {}).get("original_name") or (UPLOAD_RE.match(filename).group(1) if UPLOAD_RE.match(filename) else filename)
        return {"rid": pending.get("rid") or _safe_id(Path(original).stem), "link": pending.get("link") or f"/uploads/{filename}",
                "source": pending.get("source") or "Upload", "upload_status": pending.get("upload_status") or "Upcoming",
                "date_added": now(), "video_file": filename}

    def meta_for_video(self, filename: str) -> dict[str, Any]:
        m = UPLOAD_RE.match(filename)
        if m and filename not in self.store.data["pending_uploads"]:
            for row in self._ig_rows():
                if row["shortcode"] == m.group(1):
                    return self._ig_meta(row)
        entry = None
        try:
            entry = self._history.get(filename)
        except Exception:  # noqa: BLE001
            pass
        return self._upload_meta(filename, entry)

    def _sha_of(self, filename: Optional[str]) -> str:
        if not filename:
            return ""
        path = self.uploads_dir / filename
        if not path.is_file():
            return ""
        from shot_analysis.service import video_sha256
        return video_sha256(path)

    def discover(self) -> list[tuple[dict[str, Any], Callable[[], Optional[dict[str, Any]]]]]:
        """Every analyzed reel the catalog can see: DM'd reels (reels.db) and web-app uploads (history)."""
        import json
        found = []
        for row in self._ig_rows():
            if row["status"] != "done" or not row["result_json"]:
                continue
            raw = row["result_json"]
            def load(raw=raw):
                res = json.loads(raw)
                return res if res.get("mode") == "shots" else None
            found.append((self._ig_meta(row), load))
        ig_codes = {row["shortcode"] for row in self._ig_rows()}
        for entry in self._history.entries():
            m = UPLOAD_RE.match(entry["filename"])
            if entry.get("status") != "done" or (m and m.group(1) in ig_codes):
                continue
            fn = entry["filename"]
            meta = self._upload_meta(fn, entry)
            meta["date_added"] = _utc_to_local(entry.get("created_at"))
            found.append((meta, lambda fn=fn: (self._history.get(fn) or {}).get("result")))
        return found

    # ------------------------------------------------------------------- queue
    def enqueue(self, meta: dict[str, Any], loader: Callable[[], Optional[dict[str, Any]]], force: bool = False,
                sha: str = "") -> str:
        sha = sha or self._sha_of(meta.get("video_file"))
        rid = self.store.find_by_sha(sha) or meta["rid"]
        existing = self.store.records.get(rid)
        if existing and existing.get("sha") and sha and existing["sha"][:16] != sha[:16] and existing.get("link") != meta.get("link"):
            rid = f"{rid}-{sha[:6]}"  # a different video with the same name
            existing = self.store.records.get(rid)
        if any(t["rid"] == rid for t in self._queue) or self.current == rid:
            return rid
        if existing and existing.get("classification") and existing.get("processing_status") != "Failed" and not force and (not sha or existing.get("sha", "")[:16] == sha[:16]) \
                and not self._retry_due(existing):
            return rid  # already categorized, nothing new
        fields = {k: v for k, v in meta.items() if k != "rid"}
        if existing:  # identity fields were set when the reel first arrived; a re-run keeps them
            for k in ("date_added", "link", "source", "upload_status"):
                if existing.get(k):
                    fields.pop(k, None)
        self.store.upsert(rid, processing_status="Queued", sha=sha or (existing or {}).get("sha", ""), **fields)
        self._queue.append({"rid": rid, "loader": loader})
        self._wake.set()
        return rid

    @staticmethod
    def _retry_due(rec: dict[str, Any]) -> bool:
        """Reels categorized on thin evidence (vision quota out) are retried hourly, up to 6 times."""
        if not (rec.get("params") or {}).get("_thin") or rec.get("thin_retries", 0) >= 6:
            return False
        try:
            age = time.time() - datetime.strptime(rec.get("categorized_at", ""), "%Y-%m-%d %H:%M:%S").timestamp()
        except ValueError:
            return True
        return age > 3600 and not (rec.get("manual") or {}).get("category")

    def on_job_finished(self, job: Any) -> None:
        """AnalysisService callback (runs after history bookkeeping)."""
        if job.status != "done" or not job.result:
            return
        try:
            meta = self.meta_for_video(job.video)
            result = job.result
            # after a Resume/Restart that finished the descriptions, categorize again with the fuller evidence
            from shot_analysis.pipeline import completeness
            refreshed = getattr(job, "mode", "full") != "full" and not completeness(result)["pending"]
            rid = self.enqueue(meta, lambda: result, sha=job.sha, force=refreshed)
            self.store.data["pending_uploads"].pop(job.video, None)
            log.info("Catalog: queued %s after analysis of %s", rid, job.video)
        except Exception:  # noqa: BLE001 - must never break the analysis service
            log.exception("Catalog: could not queue %s", job.video)

    def bulk(self, force: bool = False, only: Optional[set[str]] = None) -> list[str]:
        queued = []
        for meta, loader in self.discover():
            if only and meta["rid"] not in only:
                continue
            before = len(self._queue)
            rid = self.enqueue(meta, loader, force=force)
            if len(self._queue) > before:
                queued.append(rid)
        if queued:
            self.store.log("Bulk run", "", f"{len(queued)} reel(s) queued: {', '.join(queued)}")
        return queued

    def _worker(self) -> None:
        while True:
            if not self._queue:
                self._wake.wait(5)
                self._wake.clear()
                continue
            task = self._queue.popleft()
            self.current = task["rid"]
            try:
                self._categorize(task["rid"], task["loader"])
            except Exception:  # noqa: BLE001
                log.exception("Catalog worker error on %s", task["rid"])
            finally:
                self.current = None
            self.flush_workbook()

    def flush_workbook(self, force: bool = False) -> bool:
        """Batched Excel update: write once the queue is empty, or at most every batch_s seconds
        during a long run, instead of rewriting the whole workbook after every single reel."""
        if not (self.workbook_dirty or force):
            return True
        if force or not self._queue or time.time() - self._last_write >= self.batch_s:
            return self.sync_workbook()
        return True

    def _categorize(self, rid: str, loader: Callable[[], Optional[dict[str, Any]]]) -> None:
        rec = self.store.upsert(rid, processing_status="Processing")
        try:
            result = loader()
            if not result or not result.get("shots"):
                raise RuntimeError("No shot analysis available for this reel")
            thumb, frames = _representative(result)
            eng = self.engine()
            t0 = time.time()
            params = eng.identify_parameters(result)
            llm = eng.classify(params, self.store.categories)
            cls = finalize(params, llm, self.store.categories)
            if cls.get("proposal"):
                self.store.add_proposal(cls.pop("proposal"), rid)
            else:
                cls.pop("proposal", None)
            status = "Needs Review" if cls["needs_review"] else "Categorized"
            if (rec.get("manual") or {}).get("category"):
                status = "Reviewed"
            retries = (rec.get("thin_retries", 0) + 1) if params.get("_thin") and (rec.get("params") or {}).get("_thin") else 0
            self.store.upsert(rid, params=params, classification=cls, processing_status=status, error=None, thin_retries=retries,
                              thumb_url=thumb, frames=frames, duration=(result.get("video") or {}).get("duration_s"),
                              categorized_at=now())
            self.store.log("Categorized", rid, f"{cls['primary_category']} > {cls['subcategory']} "
                           f"({int(cls['confidence'] * 100)}%, {status}) in {time.time() - t0:.0f}s"
                           + (f"; flags: {'; '.join(cls['flags'])}" if cls["flags"] else ""))
            log.info("Catalog: %s -> %s > %s (%.2f)", rid, cls["primary_category"], cls["subcategory"], cls["confidence"])
        except Exception as exc:  # noqa: BLE001
            log.exception("Catalog: categorizing %s failed", rid)
            self.store.upsert(rid, processing_status="Failed", error=str(exc)[:500])
            self.store.log("Failed", rid, str(exc))
        self.workbook_dirty = True

    # ---------------------------------------------------------------- workbook
    def _apply_manual(self) -> None:
        edits = wbk.harvest(self.workbook_path)
        st = self.store
        with st.lock:
            for rid, e in edits["reels"].items():
                rec = st.records.get(rid)
                if rec is None:
                    continue
                if (rec.get("manual") or {}).get("board_pending"):
                    continue  # changed on the mood board after the workbook was last written: the board wins
                manual = rec.setdefault("manual", {})
                status = e["upload_status"] if e["upload_status"] and e["upload_status"] != rec.get("upload_status") else ""
                new = {"category": e["category"], "subcategory": e["subcategory"], "notes": e["notes"], "upload_status": status}
                changed = {k: v for k, v in new.items() if (manual.get(k) or "") != (v or "")}
                if changed:
                    manual.update(new)
                    st.data["log"].append({"time": now(), "action": "Manual edit kept", "reel": rid,
                                           "detail": ", ".join(f"{k}={v or '(cleared)'}" for k, v in changed.items())})
                if manual.get("category"):
                    rec["processing_status"] = "Reviewed"
                elif rec.get("processing_status") == "Reviewed":
                    rec["processing_status"] = "Needs Review" if (rec.get("classification") or {}).get("flags") else "Categorized"
            skip_cats = st.data.get("skip_category_harvest", False)
            for k, e in ({} if skip_cats else edits["categories"]).items():
                cat = st.category(e["category"], e["subcategory"])
                if cat is None:
                    continue
                if e["status"] in ("Approved", "Proposed", "Rejected") and e["status"] != cat["status"]:
                    st.data["log"].append({"time": now(), "action": f"Category {e['status'].lower()}", "reel": "",
                                           "detail": f"{cat['category']} > {cat['subcategory']}"})
                    cat["status"] = e["status"]
                if e["description"] and e["description"] != cat.get("description"):
                    cat["description"] = e["description"]
            # approved proposals no longer need review
            approved = {(c["category"], c["subcategory"]) for c in st.categories if c["status"] == "Approved"}
            for rec in st.records.values():
                cls = rec.get("classification") or {}
                if (cls.get("primary_category"), cls.get("subcategory")) in approved and cls.get("flags"):
                    cls["flags"] = [f for f in cls["flags"] if not f.startswith(("Proposed category", "New category"))]
                    cls["needs_review"] = bool(cls["flags"])
                    if rec.get("processing_status") == "Needs Review" and not cls["flags"]:
                        rec["processing_status"] = "Categorized"
            st.save()

    def buckets(self) -> list[dict[str, str]]:
        """Every category a reel can be moved to (approved and proposed; retired ones are left out)."""
        return [{"category": c["category"], "subcategory": c["subcategory"], "status": c.get("status", "")}
                for c in self.store.categories if c.get("status") in ("Approved", "Proposed")]

    def approve(self, rid: str, notes: str = "") -> dict[str, Any]:
        """The reviewer confirms the reel's current bucket. It is locked in as the manual pick (so a later
        re-run cannot move it) and leaves the review list; a new category it uses is approved too."""
        st = self.store
        with st.lock:
            rec = st.records.get(rid)
            if rec is None:
                raise KeyError(rid)
            cat, sub = wbk.final_category(rec)
            meta = st.category(cat, sub)
            if meta is not None and meta.get("status") == "Proposed":
                meta["status"] = "Approved"
                st.data["log"].append({"time": now(), "action": "Category approved", "reel": rid,
                                       "detail": f"{cat} > {sub} (approved with this reel on the mood board)"})
                st.data["skip_category_harvest"] = True  # the sheet still says Proposed until it is rewritten
                for other in st.records.values():  # its other reels no longer wait for the approval
                    c = other.get("classification") or {}
                    if (c.get("primary_category"), c.get("subcategory")) == (cat, sub) and c.get("flags"):
                        c["flags"] = [f for f in c["flags"] if not f.startswith(("Proposed category", "New category"))]
                        c["needs_review"] = bool(c["flags"])
                        if other.get("processing_status") == "Needs Review" and not c["flags"]:
                            other["processing_status"] = "Categorized"
        note = notes.strip() if notes and notes.strip() else "Approved: the category is right"
        if not note.lower().startswith("approved"):
            note = "Approved: " + note
        tile = self.set_manual(rid, cat, sub, note)
        with st.lock:
            st.records[rid]["manual"]["approved"] = True
            st.save()
        return tile | {"approved": True}

    def set_manual(self, rid: str, category: str, subcategory: str, notes: str) -> dict[str, Any]:
        """Move a reel to another bucket from the mood board (or back to the engine's pick when category
        is empty). Saved at once; the workbook's Manual columns pick it up on the next batched write."""
        category, subcategory, notes = (category or "").strip(), (subcategory or "").strip(), (notes or "").strip()
        st = self.store
        with st.lock:
            rec = st.records.get(rid)
            if rec is None:
                raise KeyError(rid)
            if category:
                cat = st.category(category, subcategory)
                if cat is None or cat.get("status") not in ("Approved", "Proposed"):
                    raise ValueError(f"{category} > {subcategory} is not an active category")
                category, subcategory = cat["category"], cat["subcategory"]
                if not notes:
                    raise ValueError("Say why the bucket is changed")
            c = rec.get("classification") or {}
            before = wbk.final_category(rec)
            manual = rec.setdefault("manual", {})
            manual.update({"category": category, "subcategory": subcategory if category else "",
                           "notes": notes, "board_pending": True, "changed_at": now()})
            manual.pop("approved", None)
            if category:
                rec["processing_status"] = "Reviewed"
            elif rec.get("processing_status") == "Reviewed":
                rec["processing_status"] = "Needs Review" if c.get("flags") else "Categorized"
            after = wbk.final_category(rec)
            st.data["log"].append({"time": now(), "action": "Bucket changed on mood board" if category else "Bucket reset to engine pick",
                                   "reel": rid, "detail": f"{before[0]} > {before[1]} -> {after[0]} > {after[1]}"
                                                         + (f"; why: {notes}" if notes else "")})
            st.save()
        self.workbook_dirty = True
        log.info("Catalog: %s moved %s > %s -> %s > %s on the mood board", rid, *before, *after)
        return self._tile(rec) | {"category": after[0], "subcategory": after[1]}

    def sync_workbook(self) -> bool:
        with self._wb_lock:
            try:
                self._apply_manual()
                path = self.workbook_path
                if path.is_file() and abs(path.stat().st_mtime - self.store.data.get("workbook_mtime", 0)) > 0.001:
                    # someone edited and saved the workbook: keep that exact copy before regenerating it
                    backup = self.dir / "backups" / f"Reel_Categorization_edited_{datetime.now():%Y%m%d_%H%M%S}.xlsx"
                    shutil.copy2(path, backup)
                    self.store.log("Backup of edited workbook", "", backup.name)
                wbk.write(path, self.store.data, self.static_dir, self.base_url)
                self.store.data["workbook_mtime"] = path.stat().st_mtime
                for rec in self.store.records.values():  # the sheet now shows the board's changes
                    (rec.get("manual") or {}).pop("board_pending", None)
                self.store.data.pop("skip_category_harvest", None)  # the sheet now shows the current statuses
                self.store.data["workbook_written_at"] = now()
                self.store.save()
                if self.workbook_pending:
                    self.store.log("Workbook updated", "", "written after it was closed in Excel")
                self.workbook_pending = False
                self.workbook_dirty = False
                self._last_write = time.time()
                return True
            except PermissionError:
                if not self.workbook_pending:
                    self.store.log("Workbook locked", "", "Open in Excel; changes are saved and will be written when it is closed")
                self.workbook_pending = True
                return False

    # ------------------------------------------------------------------ uploads
    def add_upload(self, path_in_uploads: Path, original_name: str, upload_status: str = "Upcoming",
                   link: str = "", source: str = "Upload") -> dict[str, Any]:
        fn = path_in_uploads.name
        rid = _safe_id(Path(original_name).stem)
        self.store.data["pending_uploads"][fn] = {"rid": rid, "upload_status": upload_status, "link": link,
                                                  "source": source, "queued_at": now()}
        self.store.save()
        try:
            self._history.add_upload(fn, original_name, round(path_in_uploads.stat().st_size / 1048576, 2), None)
        except Exception:  # noqa: BLE001
            log.exception("Could not add %s to history", fn)
        self.store.log("Upload received", rid, f"{original_name} ({source}, {upload_status}); waiting for analysis")
        self._wake_uploads.set()
        return {"reel_id": rid, "filename": fn}

    def _uploader(self) -> None:
        """Submits uploaded videos for shot analysis when the analyser is free (never interrupts a job)."""
        from shot_analysis.service import Busy
        while True:
            self._wake_uploads.wait(20)
            self._wake_uploads.clear()
            for fn, info in list(self.store.data["pending_uploads"].items()):
                if info.get("job_id"):
                    job = self._analysis().get(info["job_id"])
                    if job is not None and job.status in ("queued", "running"):
                        continue
                    if job is not None and job.status == "error":
                        self.store.log("Analysis failed", info.get("rid", fn), job.error or "")
                        self.store.data["pending_uploads"].pop(fn, None)
                        self.store.save()
                        continue
                    if job is not None:  # done: on_job_finished already queued it
                        self.store.data["pending_uploads"].pop(fn, None)
                        self.store.save()
                        continue
                path = self.uploads_dir / fn
                if not path.is_file():
                    self.store.data["pending_uploads"].pop(fn, None)
                    continue
                try:
                    job = self._analysis().submit(path)
                except Busy:
                    break  # the analyser is on another reel; try again on the next tick
                except Exception as exc:  # noqa: BLE001
                    self.store.log("Analysis failed to start", info.get("rid", fn), str(exc))
                    self.store.data["pending_uploads"].pop(fn, None)
                    continue
                info["job_id"] = job.id
                try:
                    self._history.set_job(fn, job.id)
                except Exception:  # noqa: BLE001
                    pass
                self.store.save()
                break  # one at a time

    def scan_inbox(self) -> int:
        """Videos dropped into reel_catalog/inbox are copied to uploads and processed (originals stay)."""
        seen = self.store.data["inbox_seen"]
        n = 0
        for p in sorted((self.dir / "inbox").iterdir()):
            if p.suffix.lower() not in VIDEO_EXT or not p.is_file():
                continue
            sig = f"{p.name}|{p.stat().st_size}|{int(p.stat().st_mtime)}"
            if sig in seen or time.time() - p.stat().st_mtime < 5:  # skip files still being copied
                continue
            dest = self.uploads_dir / f"video_{datetime.now():%Y%m%d_%H%M%S}_{_safe_id(p.stem)}{p.suffix.lower()}"
            shutil.copy2(p, dest)
            seen[sig] = now()
            self.add_upload(dest, p.name, "Upcoming", source="Inbox folder")
            n += 1
        if n:
            self.store.save()
        return n

    def _sweeper(self) -> None:
        interval = int(os.getenv("CATALOG_SWEEP_S", "300"))
        time.sleep(20)
        last_full = 0.0
        while True:
            try:
                self.scan_inbox()
                if time.time() - last_full >= interval:
                    last_full = time.time()
                    self.bulk(force=False)
                if (self.workbook_pending or self.workbook_dirty) and not self._queue and self.current is None:
                    self.sync_workbook()
            except Exception:  # noqa: BLE001
                log.exception("Catalog sweep failed")
            time.sleep(30)

    # ------------------------------------------------------------------- views
    def status(self) -> dict[str, Any]:
        recs = list(self.store.records.values())
        counts: dict[str, int] = {}
        for r in recs:
            counts[r.get("processing_status", "")] = counts.get(r.get("processing_status", ""), 0) + 1
        return {"records": len(recs), "by_status": counts, "queue": [t["rid"] for t in self._queue],
                "current": self.current, "pending_uploads": list(self.store.data["pending_uploads"].keys()),
                "workbook": str(self.workbook_path), "workbook_written_at": self.store.data.get("workbook_written_at"),
                "workbook_pending": self.workbook_pending, "workbook_dirty": self.workbook_dirty, "log": self.store.data["log"][-15:][::-1]}

    def moodboard(self) -> dict[str, Any]:
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for rec in self.store.records.values():
            cat, sub = wbk.final_category(rec)
            if cat:
                groups.setdefault((cat, sub), []).append(rec)
        cats: dict[str, dict[str, Any]] = {}
        for (cat, sub), recs in groups.items():
            recs.sort(key=lambda r: r.get("categorized_at") or "", reverse=True)
            meta = self.store.category(cat, sub) or {}
            summ = wbk.summarize(recs)
            block = cats.setdefault(cat, {"category": cat, "count": 0, "subcategories": []})
            block["count"] += len(recs)
            block["subcategories"].append({
                "name": sub, "status": meta.get("status", "Manual"), "description": meta.get("description", ""),
                "common": summ["common"], "themes": summ["themes"], "aesthetics": summ["aesthetics"],
                "moods": summ["moods"], "palette": summ["palette"], "theme_line": summ["theme_line"],
                "reels": [self._tile(r) for r in recs]})
        out = sorted(cats.values(), key=lambda c: -c["count"])
        for c in out:
            c["subcategories"].sort(key=lambda s: -len(s["reels"]))
        pending = [{"id": r["reel_id"], "status": r.get("processing_status"), "error": r.get("error")}
                   for r in self.store.records.values() if r.get("processing_status") in ("Queued", "Processing", "Failed")]
        return {"generated_at": now(), "total": len(self.store.records), "categories": out, "pending": pending,
                "buckets": self.buckets(),
                "workbook_written_at": self.store.data.get("workbook_written_at")}

    @staticmethod
    def _tile(rec: dict[str, Any]) -> dict[str, Any]:
        """One reel as the frontend renders it (mood board tile and search result share this shape)."""
        src = _source_of(rec)
        # how the analyzer page (port 8000) opens this reel: ?open=reel:<shortcode> or ?open=upload:<file>
        studio_key = f"reel:{rec['reel_id']}" if src == "Instagram DM" else (
            f"upload:{rec['video_file']}" if rec.get("video_file") else None)
        return {"id": rec["reel_id"], "link": rec.get("link"), "thumb": rec.get("thumb_url"), "studio_key": studio_key,
                "frames": rec.get("frames") or [],
                "subject": (rec.get("params") or {}).get("main_subject", ""),
                "confidence": (rec.get("classification") or {}).get("confidence"),
                "status": rec.get("processing_status"),
                "source": _source_of(rec),
                "upload_status": (rec.get("manual") or {}).get("upload_status") or rec.get("upload_status"),
                "tags": (rec.get("classification") or {}).get("supporting_tags") or [],
                "occasions": (rec.get("params") or {}).get("occasion") or [],
                "formats": (rec.get("params") or {}).get("format") or [],
                "reason": (rec.get("classification") or {}).get("reason", ""),
                "flags": (rec.get("classification") or {}).get("flags") or [],
                "manual": bool((rec.get("manual") or {}).get("category")),
                "approved": bool((rec.get("manual") or {}).get("approved")),
                "manual_note": (rec.get("manual") or {}).get("notes", ""),
                "engine_pick": " > ".join(x for x in ((rec.get("classification") or {}).get("primary_category"),
                                                      (rec.get("classification") or {}).get("subcategory")) if x),
                "added": rec.get("categorized_at") or rec.get("date_added")}

    def _warm_search(self) -> None:
        """Import scikit-learn and fit a tiny matrix once, off the request path (first search would stall)."""
        try:
            from sklearn.feature_extraction.text import TfidfVectorizer

            TfidfVectorizer().fit_transform(["warm up the similarity index"])
            from . import search as sim  # noqa: F401 - import cost paid here, not on the first search
            log.info("Catalog: similarity search ready")
        except Exception:  # noqa: BLE001 - search degrades to empty results, never breaks the app
            log.exception("Catalog: could not warm the similarity search")

    def search(self, query: str, limit: int = 24) -> dict[str, Any]:
        """Reels most similar to a free-text query, using TF-IDF vector cosine similarity."""
        from . import search as sim

        query = (query or "").strip()
        hits = sim.rank(self.store.records, query, limit)
        # match is absolute (how much of the query the reel contains), not relative to the best hit,
        # so a query that matches nothing shows nothing; hide the hits under the cutoff.
        kept = [(rid, score, match) for rid, score, match in hits if match >= MIN_MATCH]
        hidden = len(hits) - len(kept)
        results = []
        for rid, score, match in kept:
            rec = self.store.records.get(rid)
            if rec is None:
                continue
            cat, sub = wbk.final_category(rec)
            tile = self._tile(rec)
            tile.update({"score": round(score, 4), "match": round(match, 4), "category": cat, "subcategory": sub})
            results.append(tile)
        return {"query": query, "count": len(results), "results": results,
                "min_match": MIN_MATCH, "hidden_below_min": hidden}
