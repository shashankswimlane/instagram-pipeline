"""The job: Run / Pause / Resume, the rolling quota guard, the hashtag-id
cache, saving Reels into their hashtag buckets, and the daily scheduler."""
from __future__ import annotations

import collections
import csv
import io
import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from config import (MAX_PAGE_SIZE, MAX_RESULTS_PER_HASHTAG, QUOTA_LIMIT,
                    QUOTA_WINDOW_SECONDS, REELS_PER_HASHTAG)
from graph import GraphClient, GraphError, Interrupted
from store import Store

TAG_RE = re.compile(r"^[^\W_][\w]*$", re.UNICODE)


# ---------------------------------------------------------------- input
def parse_bucket(text: str) -> list[str]:
    """Accept {"bucket": [...]}, a bare JSON list, CSV, or one tag per line.
    Strips '#', lowercases, drops blanks and duplicates (order kept)."""
    text = (text or "").strip()
    raw: list[str] = []
    if not text:
        return []
    if text[0] in "[{":
        data = json.loads(text)
        if isinstance(data, dict):
            data = data.get("bucket", data.get("hashtags"))
        if not isinstance(data, list):
            raise ValueError('JSON must be {"bucket": [...]} or a list of hashtags')
        raw = [str(x) for x in data]
    else:
        for row in csv.reader(io.StringIO(text)):
            raw.extend(row)
    out: list[str] = []
    for tag in raw:
        t = tag.strip().lstrip("#").strip().lower()
        if not t or t in ("hashtag", "hashtags", "bucket"):   # CSV header
            continue
        if not TAG_RE.match(t):
            raise ValueError(f"Not a valid hashtag: {tag!r}")
        if t not in out:
            out.append(t)
    return out


# ---------------------------------------------------------------- engine
class Engine:
    def __init__(self, store: Store, settings: dict, data_dir: Path, client_factory=None):
        self.store = store
        self.settings = settings
        self.data_dir = data_dir
        (data_dir / "runs").mkdir(parents=True, exist_ok=True)
        (data_dir / "logs").mkdir(parents=True, exist_ok=True)
        self._log_file = data_dir / "logs" / "hashtag_reels.log"
        self._logs: collections.deque = collections.deque(maxlen=800)
        self._log_seq = 0
        self._lock = threading.RLock()
        self._pause = threading.Event()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._scheduler: threading.Thread | None = None
        self.current_hashtag: str | None = None
        self.client_factory = client_factory or self._default_client
        self._recover()

    # ---------- logging ----------
    def log(self, level: str, msg: str) -> None:
        token = self.settings.get("access_token")
        if token:
            msg = msg.replace(token, "***")
        with self._lock:
            self._log_seq += 1
            entry = {"id": self._log_seq, "t": time.time(), "level": level, "msg": msg}
            self._logs.append(entry)
        try:
            with self._log_file.open("a", encoding="utf-8") as f:
                f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} [{level}] {msg}\n")
        except OSError:
            pass

    def logs_since(self, after: int = 0) -> list[dict]:
        with self._lock:
            return [e for e in self._logs if e["id"] > after]

    # ---------- state ----------
    @property
    def running(self) -> bool:
        return bool(self._worker and self._worker.is_alive())

    @property
    def paused(self) -> bool:
        return bool(self.store.kv_get("paused", False))

    def resumable_run(self) -> dict | None:
        run = self.store.latest_run()
        if run and run["status"] == "paused" and run["position"] < len(run["hashtags"]):
            return run
        return None

    def status(self) -> str:
        if self.running:
            return "Pausing" if self._pause.is_set() else "Running"
        if self.paused:
            return "Paused"
        run = self.store.latest_run()
        if not run:
            return "Idle"
        return {"done": "Done", "error": "Error", "paused": "Idle"}.get(run["status"], "Idle")

    def quota(self) -> dict:
        active = self.store.quota_active()
        now = time.time()
        next_free = min(active.values()) + QUOTA_WINDOW_SECONDS if active else None
        return {
            "used": len(active), "limit": QUOTA_LIMIT,
            "hashtags": sorted(({"hashtag": h, "first_queried_at": t,
                                 "frees_at": t + QUOTA_WINDOW_SECONDS} for h, t in active.items()),
                               key=lambda x: x["first_queried_at"]),
            "next_slot_frees_at": next_free if len(active) >= QUOTA_LIMIT else None,
            "now": now,
        }

    def check_bucket(self, hashtags: list[str]) -> dict:
        """Validation shown before running."""
        active = self.store.quota_active()
        new = [h for h in hashtags if h not in active]
        free = max(0, QUOTA_LIMIT - len(active))
        warnings = []
        if len(hashtags) > QUOTA_LIMIT:
            warnings.append(f"Bucket has {len(hashtags)} hashtags; the limit is {QUOTA_LIMIT}. "
                            f"Remove {len(hashtags) - QUOTA_LIMIT} before running.")
        if len(new) > free:
            skip = new[free:]
            warnings.append(f"Only {free} quota slot(s) free in the last 7 days but {len(new)} hashtag(s) "
                            f"are new; these will be skipped: {', '.join('#' + s for s in skip)}")
        return {"count": len(hashtags), "new": new, "already_in_window": [h for h in hashtags if h in active],
                "free_slots": free, "used": len(active), "limit": QUOTA_LIMIT,
                "ok": len(hashtags) <= QUOTA_LIMIT, "warnings": warnings}

    # ---------- controls ----------
    def run(self, hashtags: list[str] | None, trigger: str = "manual") -> dict:
        with self._lock:
            if self.running:
                return {"ok": False, "error": "A run is already in progress."}
            if not self.settings.get("access_token") or not self.settings.get("ig_user_id"):
                return {"ok": False, "error": "Set the access token and IG user ID in hashtag_reels/.env first."}

            resume = self.resumable_run()
            if hashtags is None:
                hashtags = self.store.kv_get("bucket", [])
            if not hashtags:
                return {"ok": False, "error": "The bucket is empty."}
            check = self.check_bucket(hashtags)
            if not check["ok"]:
                self.log("quota", check["warnings"][0])
                return {"ok": False, "error": check["warnings"][0], "check": check}

            self.store.kv_set("bucket", hashtags)
            self.store.kv_set("paused", False)
            self._pause.clear()

            if resume and resume["hashtags"] == hashtags:
                run_id = resume["id"]
                self.store.update_run(run_id, status="running")
                left = len(hashtags) - resume["position"]
                self.log("info", f"Resuming run #{run_id} at #{hashtags[resume['position']]} ({left} left)")
            else:
                if resume:
                    self.store.update_run(resume["id"], status="done")
                    self.log("info", f"Bucket changed, closing paused run #{resume['id']} and starting fresh")
                run_id = self.store.create_run(trigger, hashtags)
                self.log("info", f"Run #{run_id} started ({trigger}) for {len(hashtags)} hashtag(s): "
                                 + ", ".join("#" + h for h in hashtags))
            for w in check["warnings"]:
                self.log("quota", w)
            self._worker = threading.Thread(target=self._work, args=(run_id,), daemon=True, name="hr-worker")
            self._worker.start()
            return {"ok": True, "run_id": run_id, "resumed": bool(resume and resume["id"] == run_id),
                    "check": check}

    def pause(self) -> dict:
        with self._lock:
            self.store.kv_set("paused", True)
            if self.running:
                self._pause.set()
                self.log("info", "Pause requested: finishing the in-flight request, then stopping")
            else:
                self.log("info", "Paused: the daily schedule will not fire until you press Run")
            return {"ok": True}

    # ---------- worker ----------
    def _default_client(self) -> GraphClient:
        s = self.settings
        return GraphClient(s["graph_base"], s["access_token"], s["ig_user_id"], delay=s["request_delay"],
                           log=self.log, wait=lambda secs: self._pause.wait(secs))

    def _work(self, run_id: int) -> None:
        run = self.store.get_run(run_id)
        hashtags, results, pos = run["hashtags"], run["results"], run["position"]
        client = self.client_factory()
        meta_quota_hit = False
        final = "done"
        try:
            while pos < len(hashtags):
                if self._pause.is_set():
                    final = "paused"
                    break
                tag = hashtags[pos]
                self.current_hashtag = tag
                res = self._do_hashtag(client, tag, run_id, meta_quota_hit)
                if res.get("meta_quota"):
                    meta_quota_hit = True
                if res["status"] == "interrupted":
                    # Paused mid-hashtag: whatever was collected is already in
                    # the bucket; resume redoes this hashtag (its id is cached
                    # and its slot already counted, so no new quota is used).
                    results[tag] = res
                    self.store.update_run(run_id, results=results, position=pos)
                    final = "paused"
                    break
                results[tag] = res
                pos += 1
                self.store.update_run(run_id, results=results, position=pos)
                self._write_buckets_snapshot()
                if res.get("fatal"):
                    final = "error"
                    break
        except Exception as e:  # never leave the run stuck in "running"
            self.log("error", f"Run #{run_id} crashed: {type(e).__name__}: {e}")
            final = "error"
        finally:
            self.current_hashtag = None
            fields = {"status": final}
            if final != "paused":
                fields["finished_at"] = time.time()
            self.store.update_run(run_id, **fields)
            out = self._write_output(run_id)
            self.store.update_run(run_id, output_file=str(out))
            if final == "paused":
                self.store.kv_set("paused", True)
                self.log("info", f"Run #{run_id} paused at #{hashtags[pos]} · press Run to resume")
            else:
                got = sum(len(r.get("reels", [])) for r in results.values())
                self.log("info" if final == "done" else "error",
                         f"Run #{run_id} {final}: {got} Reel(s) across {len(results)} hashtag(s) · "
                         f"{client.request_count} request(s) · results in {out.name}")
            self._pause.clear()

    def _do_hashtag(self, client: GraphClient, tag: str, run_id: int, meta_quota_hit: bool) -> dict:
        res: dict = {"status": "ok", "reels": [], "scanned": 0, "pages": 0, "note": "",
                     "fetched_at": time.time()}
        in_window = self.store.quota_in_window(tag)
        hashtag_id = self.store.cached_hashtag_id(tag) if in_window else None

        # 1. Resolve the hashtag id: cache first, search only when needed.
        if hashtag_id:
            self.log("info", f"#{tag}: hashtag id {hashtag_id} from cache (no quota used)")
        else:
            reserved_at = None
            if not in_window:
                if meta_quota_hit:
                    return {**res, "status": "skipped_quota",
                            "note": "Meta reported the 30-hashtag limit earlier in this run"}
                reserved_at = time.time()
                if not self.store.quota_reserve(tag, reserved_at):
                    q = self.store.quota_used()
                    self.log("quota", f"#{tag}: skipped, {q}/{QUOTA_LIMIT} unique hashtags already used "
                                      f"in the last 7 days")
                    return {**res, "status": "skipped_quota",
                            "note": f"Quota full ({q}/{QUOTA_LIMIT} in last 7 days)"}
                self.log("quota", f"#{tag}: new unique hashtag, quota now "
                                  f"{self.store.quota_used()}/{QUOTA_LIMIT}")
            try:
                hashtag_id = client.hashtag_search(tag)
            except Interrupted:
                if reserved_at:
                    self.store.quota_release(tag, reserved_at)
                return {**res, "status": "interrupted", "note": "Paused before the hashtag was resolved"}
            except GraphError as e:
                if reserved_at and (not e.reached_meta or e.is_permission):
                    self.store.quota_release(tag, reserved_at)   # Meta never ran the search
                if e.is_hashtag_quota:
                    self.log("quota", f"#{tag}: Meta says the hashtag limit is reached: {e}")
                    return {**res, "status": "skipped_quota", "note": str(e), "meta_quota": True}
                if e.is_permission:
                    self.log("error", f"#{tag}: permission problem, stopping the run. {e}")
                    return {**res, "status": "error", "note": str(e), "fatal": True}
                return {**res, "status": "error", "note": str(e)}
            self.store.cache_hashtag_id(tag, hashtag_id)
            self.log("info", f"#{tag}: resolved to hashtag id {hashtag_id}")
        res["hashtag_id"] = hashtag_id

        # 2. Page through top_media until 5 VIDEO items (or the 200 cap).
        limit = max(1, min(self.settings.get("page_limit", 25), MAX_PAGE_SIZE))
        after = None
        try:
            while len(res["reels"]) < REELS_PER_HASHTAG and res["scanned"] < MAX_RESULTS_PER_HASHTAG:
                if self._pause.is_set():
                    res["status"] = "interrupted"
                    break
                page = client.top_media_page(hashtag_id, min(limit, MAX_RESULTS_PER_HASHTAG - res["scanned"]),
                                             after)
                items = page.get("data") or []
                res["pages"] += 1
                res["scanned"] += len(items)
                for item in items:
                    if item.get("media_type") == "VIDEO":
                        res["reels"].append({k: item.get(k) for k in (
                            "id", "permalink", "caption", "timestamp", "like_count", "comments_count",
                            "media_url", "media_type")})
                        if len(res["reels"]) >= REELS_PER_HASHTAG:
                            break
                paging = page.get("paging") or {}
                after = (paging.get("cursors") or {}).get("after") if paging.get("next") else None
                if not items or not after:
                    break
        except Interrupted:
            res["status"] = "interrupted"
        except GraphError as e:
            res["status"] = "error" if not res["reels"] else "partial"
            res["note"] = str(e)
            if e.is_permission:
                res["fatal"] = True

        # 3. Save what we got into this hashtag's bucket (dedup by reel id).
        if res["reels"]:
            added, updated = self.store.save_reels(tag, res["reels"], run_id)
            res["added"], res["updated"] = added, updated
            self.log("ok", f"#{tag}: {len(res['reels'])} Reel(s) from {res['scanned']} item(s) / "
                           f"{res['pages']} page(s) · bucket +{added} new, {updated} refreshed")
        elif res["status"] == "ok":
            res["note"] = f"No VIDEO items in the first {res['scanned']} top media"
            self.log("warn", f"#{tag}: {res['note']}")
        return res

    # ---------- files ----------
    def _write_output(self, run_id: int) -> Path:
        run = self.store.get_run(run_id)
        ts = datetime.fromtimestamp(run["started_at"]).strftime("%Y%m%d_%H%M%S")
        path = self.data_dir / "runs" / f"run_{run_id:04d}_{ts}.json"
        payload = {**run, "written_at": datetime.now().isoformat(timespec="seconds"),
                   "started_at_iso": datetime.fromtimestamp(run["started_at"]).isoformat(timespec="seconds"),
                   "quota": {"used": self.store.quota_used(), "limit": QUOTA_LIMIT}}
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        self._write_buckets_snapshot()
        return path

    def _write_buckets_snapshot(self) -> None:
        path = self.data_dir / "buckets.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"updated_at": datetime.now().isoformat(timespec="seconds"),
                                   "buckets": self.store.buckets()}, indent=2, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(path)

    # ---------- restart recovery ----------
    def _recover(self) -> None:
        run = self.store.latest_run()
        if run and run["status"] == "running":
            self.store.update_run(run["id"], status="paused")
            self.log("warn", f"Run #{run['id']} was interrupted by a restart; press Run to resume it")

    # ---------- daily scheduler ----------
    def schedule(self) -> dict:
        return self.store.kv_get("schedule", {"enabled": False, "time": "09:00"})

    def set_schedule(self, enabled: bool, at: str) -> dict:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at or ""):
            raise ValueError("Time must be HH:MM (24h)")
        self.store.kv_set("schedule", {"enabled": bool(enabled), "time": at})
        # A time that has already passed today waits for tomorrow, so saving the
        # setting never fires an immediate run.
        if datetime.now().strftime("%H:%M") >= at:
            self.store.kv_set("last_scheduled_date", datetime.now().date().isoformat())
        self.log("info", f"Daily run {'on' if enabled else 'off'} at {at} (this PC's local time)")
        return self.schedule()

    def scheduler_tick(self, now: datetime | None = None) -> str | None:
        now = now or datetime.now()
        cfg = self.schedule()
        today = now.date().isoformat()
        if not cfg.get("enabled") or now.strftime("%H:%M") < cfg["time"]:
            return None
        if self.store.kv_get("last_scheduled_date") == today:
            return None
        self.store.kv_set("last_scheduled_date", today)
        if self.paused:
            self.log("info", f"Daily run for {today} skipped: the job is paused")
            return "skipped_paused"
        if self.running:
            self.log("info", f"Daily run for {today} skipped: a run is already in progress")
            return "skipped_running"
        r = self.run(None, trigger="schedule")
        if not r["ok"]:
            self.log("error", f"Daily run for {today} could not start: {r['error']}")
            return "failed"
        return "started"

    def start_scheduler(self, every: float = 20.0) -> None:
        def loop():
            while not self._stop.wait(every):
                try:
                    self.scheduler_tick()
                except Exception as e:
                    self.log("error", f"Scheduler error: {e}")
        self._scheduler = threading.Thread(target=loop, daemon=True, name="hr-scheduler")
        self._scheduler.start()

    def shutdown(self) -> None:
        self._stop.set()
        if self.running:
            self._pause.set()
            self._worker.join(timeout=35)
