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
def _clean_tag(tag: str) -> str:
    return str(tag).strip().lstrip("#").strip().lower()


def _add_tag(out: list[str], tag: str, mapping: dict[str, str], category: str = "") -> None:
    t = _clean_tag(tag)
    if not t or t in ("hashtag", "hashtags", "tag", "tags", "bucket"):   # CSV/JSON header
        return
    if not TAG_RE.match(t):
        raise ValueError(f"Not a valid hashtag: {tag!r}")
    if t not in out:
        out.append(t)
    c = (category or "").strip()
    if c:
        mapping[t] = c


def parse_bucket_document(text: str) -> tuple[list[str], dict[str, str]]:
    """Accept {"bucket": [...]} (optionally with "categories": {tag: category}),
    a bare JSON list (strings or {"hashtag", "category"} objects), CSV with an
    optional header (hashtag,category), or one tag per line.

    Returns (hashtags, {hashtag: category}). Tags are lower-cased, '#' stripped
    and duplicates dropped (first occurrence order kept)."""
    text = (text or "").strip()
    out: list[str] = []
    categories: dict[str, str] = {}
    if not text:
        return out, categories

    if text[0] in "[{":
        data = json.loads(text)
        if isinstance(data, dict):
            raw_map = data.get("categories", data.get("mapping")) or {}
            if isinstance(raw_map, list):
                raw_map = {str(x.get("hashtag") or x.get("tag") or ""): str(x.get("category") or "")
                           for x in raw_map if isinstance(x, dict)}
            if not isinstance(raw_map, dict):
                raise ValueError('"categories" must be an object {hashtag: category}')
            raw = data.get("bucket", data.get("hashtags"))
            if not isinstance(raw, list):
                raise ValueError('JSON must be {"bucket": [...]} or a list of hashtags')
            for x in raw:
                if isinstance(x, dict):
                    _add_tag(out, x.get("hashtag") or x.get("tag") or "", categories,
                             str(x.get("category") or ""))
                else:
                    _add_tag(out, str(x), categories)
            for k, v in raw_map.items():
                t = _clean_tag(k)
                if t in out and str(v or "").strip():
                    categories[t] = str(v).strip()
            return out, {t: categories[t] for t in out if t in categories}

        if not isinstance(data, list):
            raise ValueError('JSON must be {"bucket": [...]} or a list of hashtags')
        for x in data:
            if isinstance(x, dict):
                _add_tag(out, x.get("hashtag") or x.get("tag") or "", categories,
                         str(x.get("category") or ""))
            else:
                _add_tag(out, str(x), categories)
        return out, {t: categories[t] for t in out if t in categories}

    rows = [row for row in csv.reader(io.StringIO(text)) if any(c.strip() for c in row)]
    if not rows:
        return out, categories

    header = [c.strip().lower().lstrip("#") for c in rows[0]]
    tag_headers = {"hashtag", "hashtags", "tag", "tags", "bucket"}
    cat_headers = {"category", "categories", "bucket category", "catalog category", "reel category"}
    has_header = any(c in tag_headers for c in header)
    if has_header:
        tag_col = next(i for i, c in enumerate(header) if c in tag_headers)
        cat_col = next((i for i, c in enumerate(header) if c in cat_headers), None)
        rows = rows[1:]
    else:
        tag_col, cat_col = 0, None

    # Two-column CSV without a header: treat column 2 as a category when its
    # values are not valid tag tokens (e.g. "Fashion & Ethnic").
    if cat_col is None and any(len(r) > 1 for r in rows):
        looks_like_pairs = any(len(r) > 1 and r[1].strip() and not TAG_RE.match(_clean_tag(r[1]))
                               for r in rows)
        if looks_like_pairs:
            cat_col = 1

    for row in rows:
        if not row:
            continue
        if cat_col is None:
            for cell in row:
                _add_tag(out, cell, categories)
        else:
            if len(row) <= tag_col:
                continue
            _add_tag(out, row[tag_col], categories, row[cat_col] if len(row) > cat_col else "")
    return out, {t: categories[t] for t in out if t in categories}


def parse_bucket(text: str) -> list[str]:
    """Hashtags only (see parse_bucket_document for the optional category map)."""
    return parse_bucket_document(text)[0]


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
        self.on_reels_saved = lambda: None   # app wires the 8010 hand-off here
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

    def save_bucket(self, hashtags: list[str], categories: dict[str, str] | None = None) -> None:
        """Persist the bucket and its hashtag -> category mapping. A mapping that
        is missing in the new input keeps the stored label for the same tag."""
        self.store.kv_set("bucket", hashtags)
        old = self.store.kv_get("bucket_categories", {}) or {}
        new = categories or {}
        merged = {t: (new.get(t) or old.get(t) or "").strip() for t in hashtags}
        self.store.kv_set("bucket_categories", {t: c for t, c in merged.items() if c})

    # ---------- controls ----------
    def run(self, hashtags: list[str] | None, trigger: str = "manual",
            categories: dict[str, str] | None = None) -> dict:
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

            self.save_bucket(hashtags, categories)
            self.store.kv_set("paused", False)
            self.store.kv_set("auto_resume_at", None)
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
            self.store.kv_set("auto_resume_at", None)   # a person's Pause is never auto-resumed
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
        throttled = False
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
                if res.get("throttled"):
                    throttled = True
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
            if final == "paused" and throttled:
                # Stop calling Meta; the scheduler resumes this run by itself
                # once the hour has passed (no new quota: these ids are cached).
                at = time.time() + self.settings.get("throttle_pause_s", 3900)
                self.store.kv_set("paused", True)
                self.store.kv_set("auto_resume_at", at)
                self.log("rate", f"Run #{run_id} paused at #{hashtags[pos]}: Meta's hourly limit. "
                                 f"No more calls now; it resumes by itself at "
                                 f"{datetime.fromtimestamp(at):%H:%M} (or press Run)")
            elif final == "paused":
                self.store.kv_set("paused", True)
                self.store.kv_set("auto_resume_at", None)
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
                if reserved_at and (not e.reached_meta or e.is_permission or e.is_app_throttle):
                    self.store.quota_release(tag, reserved_at)   # Meta never ran the search
                if e.is_app_throttle:
                    return {**res, "status": "interrupted", "throttled": True,
                            "note": f"Meta's hourly limit: {e}"}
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
        #    Meta's top_media leaves Reels out until 16 Feb 2027, so when it
        #    has fewer than 5 videos the same hashtag id is also paged through
        #    recent_media (last 24 h). That edge counts against the same
        #    hashtag, which is already in the window, so it uses no new slot.
        limit = max(1, min(self.settings.get("page_limit", 50), MAX_PAGE_SIZE))
        res["sources"] = {}
        sources = [("top_media", client.top_media_page)]
        skip_until = self.settings.get("skip_top_media_before")   # e.g. "2027-02-16"
        if skip_until and datetime.now().date().isoformat() < skip_until:
            sources = []          # top_media has no Reels yet: don't spend a call on it
        if self.settings.get("recent_fallback", True) and hasattr(client, "recent_media_page"):
            sources.append(("recent_media", client.recent_media_page))
        try:
            for source, fetch in sources:
                if len(res["reels"]) >= REELS_PER_HASHTAG or res["status"] == "interrupted":
                    break
                if source != "top_media" and "top_media" in res["sources"]:
                    self.log("info", f"#{tag}: top_media gave {len(res['reels'])} video(s), "
                                     f"trying recent_media (same hashtag, no new quota)")
                cap = (self.settings.get("top_media_scan", MAX_RESULTS_PER_HASHTAG)
                       if source == "top_media" else MAX_RESULTS_PER_HASHTAG)
                rank_all = source == "recent_media" and self.settings.get("rank_by_engagement", True)
                if source == "recent_media":
                    cap = self.settings.get("recent_scan", MAX_RESULTS_PER_HASHTAG)
                found = self._page_videos(fetch, hashtag_id, limit, source, res, cap, rank_all)
                res["sources"][source] = found
        except Interrupted:
            res["status"] = "interrupted"
        except GraphError as e:
            if e.is_app_throttle:
                res["status"], res["throttled"] = "interrupted", True
                res["note"] = f"Meta's hourly limit: {e}"
            else:
                res["status"] = "error" if not res["reels"] else "partial"
                res["note"] = str(e)
                if e.is_permission:
                    res["fatal"] = True

        # 3. Most likes + comments first, then save into this hashtag's bucket
        #    (dedup by reel id).
        res["reels"].sort(key=lambda r: -self._engagement(r))
        if res["reels"]:
            added, updated = self.store.save_reels(tag, res["reels"], run_id)
            res["added"], res["updated"] = added, updated
            self.on_reels_saved()
            self.log("ok", f"#{tag}: {len(res['reels'])} Reel(s) from {res['scanned']} item(s) / "
                           f"{res['pages']} page(s) · bucket +{added} new, {updated} refreshed")
        elif res["status"] == "ok":
            f = self.reel_filter()
            below = res.get("below_filter", 0)
            res["note"] = (f"No Reel with {f['min_likes']:,}+ likes or {f['min_comments']:,}+ comments in the "
                           f"{res['scanned']} posts checked ({below} Reel(s) below the bar)"
                           if below else f"No VIDEO items in the {res['scanned']} top/recent media checked")
            self.log("warn", f"#{tag}: {res['note']}")
        return res

    def reel_filter(self) -> dict:
        f = self.store.kv_get("reel_filter") or {}
        return {"min_likes": int(f.get("min_likes", self.settings.get("min_likes", 0)) or 0),
                "min_comments": int(f.get("min_comments", self.settings.get("min_comments", 0)) or 0)}

    def set_reel_filter(self, min_likes: int, min_comments: int) -> dict:
        if min_likes < 0 or min_comments < 0:
            raise ValueError("Use 0 or more")
        self.store.kv_set("reel_filter", {"min_likes": int(min_likes), "min_comments": int(min_comments)})
        self.log("info", f"Reel filter: {min_likes:,}+ likes OR {min_comments:,}+ comments"
                         + (" (off)" if not min_likes and not min_comments else ""))
        return self.reel_filter()

    def _qualifies(self, item: dict, f: dict) -> bool:
        """Kept if likes >= min_likes OR comments >= min_comments. Hidden like
        counts only count by comments. Both 0 = no filter."""
        ml, mc = f["min_likes"], f["min_comments"]
        if not ml and not mc:
            return True
        likes, comments = item.get("like_count"), item.get("comments_count") or 0
        return bool((ml and likes is not None and likes >= ml) or (mc and comments >= mc))

    @staticmethod
    def _engagement(item: dict) -> int:
        return (item.get("like_count") or 0) + (item.get("comments_count") or 0)

    def _page_videos(self, fetch, hashtag_id: str, limit: int, source: str, res: dict,
                     cap: int = MAX_RESULTS_PER_HASHTAG, rank_all: bool = False) -> int:
        """Collect VIDEO items (Reels) from one edge.

        rank_all=False: stop as soon as 5 are found (top_media is already
        ordered by popularity). rank_all=True (recent_media): read up to `cap`
        items, then keep the Reels with the most likes + comments. Either way
        Reels that Meta gives a media_url for come first, because only those
        can go on to the 8010 pipeline."""
        after, scanned = None, 0
        seen = {r["id"] for r in res["reels"]}
        need = REELS_PER_HASHTAG - len(res["reels"])
        cap = max(1, min(cap, MAX_RESULTS_PER_HASHTAG))
        pool: list[dict] = []
        f = self.reel_filter()
        while scanned < cap and (rank_all or len(pool) < need):
            if self._pause.is_set():
                res["status"] = "interrupted"
                break
            page = fetch(hashtag_id, min(limit, cap - scanned), after)
            items = page.get("data") or []
            res["pages"] += 1
            res["scanned"] += len(items)
            scanned += len(items)
            for item in items:
                if item.get("media_type") == "VIDEO" and item.get("id") not in seen:
                    if not self._qualifies(item, f):
                        res["below_filter"] = res.get("below_filter", 0) + 1
                        continue
                    seen.add(item.get("id"))
                    reel = {k: item.get(k) for k in (
                        "id", "permalink", "caption", "timestamp", "like_count", "comments_count",
                        "media_url", "media_type")}
                    reel["source"] = source
                    pool.append(reel)
            paging = page.get("paging") or {}
            after = (paging.get("cursors") or {}).get("after") if paging.get("next") else None
            if not items or not after:
                break
        if rank_all:
            pool.sort(key=lambda r: (not r.get("media_url"), -self._engagement(r)))
        picked = pool[:max(0, need)]
        res["reels"].extend(picked)
        return len(picked)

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
                                   "categories": self.store.kv_get("bucket_categories", {}),
                                   "buckets": self.store.buckets()}, indent=2, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(path)

    # ---------- restart recovery ----------
    def _recover(self) -> None:
        run = self.store.latest_run()
        if run and run["status"] == "running":
            self.store.update_run(run["id"], status="paused")
            self.store.kv_set("paused", True)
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
        at = self.store.kv_get("auto_resume_at")
        if at and now.timestamp() >= at and not self.running and self.resumable_run():
            self.log("info", "Meta's hourly limit should have reset: resuming the paused run")
            self.store.kv_set("auto_resume_at", None)
            r = self.run(None, trigger="manual")
            return "resumed" if r["ok"] else "failed"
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
