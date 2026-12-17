"""SQLite persistence: quota timestamps, hashtag-id cache, buckets of saved
Reels, run history and job/scheduler state. Everything survives restarts."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

from config import QUOTA_LIMIT, QUOTA_WINDOW_SECONDS

SCHEMA = """
CREATE TABLE IF NOT EXISTS quota (
    hashtag          TEXT PRIMARY KEY,
    first_queried_at REAL NOT NULL          -- start of this hashtag's 7-day window
);
CREATE TABLE IF NOT EXISTS hashtag_cache (
    hashtag     TEXT PRIMARY KEY,
    hashtag_id  TEXT NOT NULL,
    resolved_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS bucket_reels (
    hashtag        TEXT NOT NULL,
    reel_id        TEXT NOT NULL,
    permalink      TEXT,
    caption        TEXT,
    timestamp      TEXT,
    like_count     INTEGER,
    comments_count INTEGER,
    media_url      TEXT,
    media_type     TEXT,
    first_saved_at REAL NOT NULL,
    last_seen_at   REAL NOT NULL,
    last_run_id    INTEGER,
    PRIMARY KEY (hashtag, reel_id)
);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger     TEXT NOT NULL,              -- manual | schedule
    started_at  REAL NOT NULL,
    finished_at REAL,
    status      TEXT NOT NULL,              -- running | paused | done | error
    hashtags    TEXT NOT NULL,              -- JSON list, run order
    position    INTEGER NOT NULL DEFAULT 0, -- index of the next hashtag to do
    results     TEXT NOT NULL DEFAULT '{}', -- JSON {hashtag: {status, reels, note}}
    output_file TEXT
);
CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


SHORTCODE_RE = re.compile(r"instagram\.com/(?:[\w.]+/)?(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)")


def shortcode_from_permalink(url: str | None) -> str | None:
    m = SHORTCODE_RE.search(url or "")
    return m.group(1) if m else None


class Store:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.path = db_path
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(db_path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        # Hand-off to the 8010 pipeline (added later; old DBs get the columns here).
        for col in ("source TEXT", "shortcode TEXT", "pipeline_status TEXT", "pipeline_note TEXT",
                    "video_path TEXT", "pipeline_updated_at REAL"):
            try:
                self._db.execute(f"ALTER TABLE bucket_reels ADD COLUMN {col}")
            except sqlite3.OperationalError:
                pass
        self._db.commit()

    # ---------- generic key/value ----------
    def kv_get(self, key: str, default=None):
        with self._lock:
            row = self._db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def kv_set(self, key: str, value) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)),
            )
            self._db.commit()

    # ---------- quota (rolling 7-day window of unique hashtags) ----------
    def quota_active(self, now: float | None = None) -> dict[str, float]:
        """Hashtags whose first query is inside the current 7-day window."""
        now = now or time.time()
        with self._lock:
            rows = self._db.execute(
                "SELECT hashtag, first_queried_at FROM quota WHERE first_queried_at > ?",
                (now - QUOTA_WINDOW_SECONDS,),
            ).fetchall()
        return {r["hashtag"]: r["first_queried_at"] for r in rows}

    def quota_used(self, now: float | None = None) -> int:
        return len(self.quota_active(now))

    def quota_in_window(self, hashtag: str, now: float | None = None) -> bool:
        return hashtag in self.quota_active(now)

    def quota_reserve(self, hashtag: str, now: float | None = None) -> bool:
        """Claim a slot for a hashtag that is NOT already in the window.

        Done atomically, before the request is sent, so the job can never send
        a 31st unique hashtag. Returns False when the window is full.
        Repeat queries inside the window never come here, so they neither count
        nor move the timer.
        """
        now = now or time.time()
        with self._lock:
            active = self.quota_active(now)
            if hashtag in active:
                return True
            if len(active) >= QUOTA_LIMIT:
                return False
            self._db.execute(
                "INSERT INTO quota(hashtag, first_queried_at) VALUES(?,?) "
                "ON CONFLICT(hashtag) DO UPDATE SET first_queried_at=excluded.first_queried_at",
                (hashtag, now),
            )
            self._db.commit()
            return True

    def quota_release(self, hashtag: str, reserved_at: float) -> None:
        """Undo a reservation when the request never reached Meta (network error)."""
        with self._lock:
            self._db.execute(
                "DELETE FROM quota WHERE hashtag=? AND first_queried_at=?", (hashtag, reserved_at)
            )
            self._db.commit()

    def quota_rows(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT hashtag, first_queried_at FROM quota ORDER BY first_queried_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------- hashtag id cache ----------
    def cached_hashtag_id(self, hashtag: str) -> str | None:
        with self._lock:
            row = self._db.execute(
                "SELECT hashtag_id FROM hashtag_cache WHERE hashtag=?", (hashtag,)
            ).fetchone()
        return row["hashtag_id"] if row else None

    def cache_hashtag_id(self, hashtag: str, hashtag_id: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO hashtag_cache(hashtag,hashtag_id,resolved_at) VALUES(?,?,?) "
                "ON CONFLICT(hashtag) DO UPDATE SET hashtag_id=excluded.hashtag_id, resolved_at=excluded.resolved_at",
                (hashtag, hashtag_id, time.time()),
            )
            self._db.commit()

    # ---------- buckets of saved Reels ----------
    def save_reels(self, hashtag: str, reels: list[dict], run_id: int | None) -> tuple[int, int]:
        """Append Reels to the hashtag's bucket, deduplicated by reel id.

        New ids are inserted; ids already in the bucket get their counts
        refreshed. Returns (added, updated)."""
        added = updated = 0
        now = time.time()
        with self._lock:
            for r in reels:
                exists = self._db.execute(
                    "SELECT 1 FROM bucket_reels WHERE hashtag=? AND reel_id=?", (hashtag, r["id"])
                ).fetchone()
                if exists:
                    self._db.execute(
                        "UPDATE bucket_reels SET permalink=?, caption=?, timestamp=?, like_count=?, "
                        "comments_count=?, media_url=?, media_type=?, last_seen_at=?, last_run_id=?, "
                        "source=COALESCE(source, ?), shortcode=COALESCE(shortcode, ?), "
                        "pipeline_status=CASE WHEN pipeline_status IS NULL OR pipeline_status='download_failed' "
                        "THEN 'pending' ELSE pipeline_status END "
                        "WHERE hashtag=? AND reel_id=?",
                        (r.get("permalink"), r.get("caption"), r.get("timestamp"), r.get("like_count"),
                         r.get("comments_count"), r.get("media_url"), r.get("media_type"), now, run_id, r.get("source"),
                         shortcode_from_permalink(r.get("permalink")), hashtag, r["id"]),
                    )
                    updated += 1
                else:
                    self._db.execute(
                        "INSERT INTO bucket_reels(hashtag, reel_id, permalink, caption, timestamp, like_count, "
                        "comments_count, media_url, media_type, first_saved_at, last_seen_at, last_run_id, source, "
                        "shortcode, pipeline_status) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (hashtag, r["id"], r.get("permalink"), r.get("caption"), r.get("timestamp"),
                         r.get("like_count"), r.get("comments_count"), r.get("media_url"),
                         r.get("media_type"), now, now, run_id, r.get("source"),
                         shortcode_from_permalink(r.get("permalink")), "pending"),
                    )
                    added += 1
            self._db.commit()
        return added, updated

    # ---------- 8010 pipeline hand-off ----------
    def pipeline_rows(self, statuses: tuple[str, ...] | None = None) -> list[dict]:
        """One row per distinct shortcode (a reel can sit in two buckets)."""
        q = "SELECT * FROM bucket_reels WHERE shortcode IS NOT NULL"
        args: tuple = ()
        if statuses:
            q += f" AND COALESCE(pipeline_status,'pending') IN ({','.join('?' * len(statuses))})"
            args = statuses
        with self._lock:
            rows = self._db.execute(q + " ORDER BY first_saved_at", args).fetchall()
        return [dict(r) for r in rows]

    def set_pipeline(self, shortcode: str, status: str, note: str = "", video_path: str | None = None) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE bucket_reels SET pipeline_status=?, pipeline_note=?, pipeline_updated_at=?, "
                "video_path=COALESCE(?, video_path) WHERE shortcode=?",
                (status, note[:500], time.time(), video_path, shortcode))
            self._db.commit()

    def buckets(self) -> dict[str, list[dict]]:
        with self._lock:
            rows = self._db.execute(
                # Rejected Reels are kept only as a row (so they are never fetched
                # or offered again) and are not shown anywhere.
                "SELECT * FROM bucket_reels WHERE COALESCE(pipeline_status,'') != 'rejected' "
                "ORDER BY hashtag, first_saved_at DESC, like_count DESC"
            ).fetchall()
        out: dict[str, list[dict]] = {}
        for r in rows:
            out.setdefault(r["hashtag"], []).append(dict(r))
        return out

    # ---------- runs ----------
    def create_run(self, trigger: str, hashtags: list[str]) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO runs(trigger, started_at, status, hashtags) VALUES(?,?,?,?)",
                (trigger, time.time(), "running", json.dumps(hashtags)),
            )
            self._db.commit()
            return cur.lastrowid

    def update_run(self, run_id: int, **fields) -> None:
        if not fields:
            return
        cols, vals = [], []
        for k, v in fields.items():
            cols.append(f"{k}=?")
            vals.append(json.dumps(v) if k in ("results", "hashtags") else v)
        with self._lock:
            self._db.execute(f"UPDATE runs SET {', '.join(cols)} WHERE id=?", (*vals, run_id))
            self._db.commit()

    def get_run(self, run_id: int) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return self._run_dict(row) if row else None

    def latest_run(self) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        return self._run_dict(row) if row else None

    def recent_runs(self, n: int = 10) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (n,)).fetchall()
        return [self._run_dict(r) for r in rows]

    @staticmethod
    def _run_dict(row) -> dict:
        d = dict(row)
        d["hashtags"] = json.loads(d["hashtags"])
        d["results"] = json.loads(d["results"])
        return d
