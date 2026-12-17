"""Hand fetched Reels to the 8010 pipeline and follow them until 8000 is done.

For every Reel saved into a hashtag bucket:
  pending      -> download the video from Meta's media_url (official, signed URL,
                  so it is fetched right away before it expires)
  downloaded   -> POST 8010 /reels/enqueue (8010 copies the file, no yt-dlp)
  queued / processing -> 8010 has it in its queue / is running it through 8000
  done         -> shot detailing finished; 8010 (and the 8000 list) now show it
  failed / no_media / download_failed -> shown on 8020 with the reason

The 8020 page shows each Reel with this status. 8010 keeps hashtag Reels out of
its /reels list until they are done.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable

import requests

PIPE_MAP = {"queued": "queued", "processing": "processing", "done": "done", "failed": "failed"}


class PipelineLink:
    def __init__(self, store, settings: dict, data_dir: Path, log: Callable[[str, str], None],
                 categories: Callable[[], dict] = dict, http: requests.Session | None = None):
        self.store = store
        self.base = settings.get("pipeline_url", "http://127.0.0.1:8010").rstrip("/")
        self.enabled = settings.get("send_to_pipeline", True)
        self.video_dir = data_dir / "videos"
        self.video_dir.mkdir(parents=True, exist_ok=True)
        self.log = log
        self.categories = categories
        self.http = http or requests.Session()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self.reachable: bool | None = None
        self._lock = threading.Lock()

    # ---------- steps ----------
    def _download(self, row: dict) -> None:
        sc = row["shortcode"]
        if not row.get("media_url"):
            self.store.set_pipeline(sc, "no_media", "Meta returned no media_url (owner turned off downloads "
                                                    "or the audio is copyrighted), so it can't be fetched "
                                                    "through the official API")
            self.log("warn", f"{sc}: no media_url from Meta, not sent to the pipeline")
            return
        out = self.video_dir / f"{sc}.mp4"
        if not (out.exists() and out.stat().st_size > 0):
            try:
                with self.http.get(row["media_url"], stream=True, timeout=120) as r:
                    r.raise_for_status()
                    tmp = out.with_suffix(".part")
                    with open(tmp, "wb") as fh:
                        for chunk in r.iter_content(1 << 20):
                            fh.write(chunk)
                    tmp.replace(out)
            except requests.RequestException as e:
                status = getattr(getattr(e, "response", None), "status_code", None)
                # A signed media_url expires; the next run refreshes it.
                self.store.set_pipeline(sc, "download_failed",
                                        f"Video download failed ({status or type(e).__name__}); "
                                        "it will be retried after the next run refreshes the link")
                self.log("warn", f"{sc}: video download failed ({status or type(e).__name__})")
                return
        self.store.set_pipeline(sc, "downloaded", "Video saved, waiting to be sent to 8010", str(out))
        self.log("ok", f"{sc}: video downloaded ({out.stat().st_size // 1024} KB)")

    def _enqueue(self, rows: list[dict]) -> None:
        """rows = every bucket entry of one shortcode; each bucket is reported to 8010,
        which queues the reel once and remembers all its buckets."""
        sc = rows[0]["shortcode"]
        video = next((r["video_path"] for r in rows if r.get("video_path")), "")
        cats = self.categories()
        for row in rows:
            payload = {"shortcode": sc, "url": row["permalink"], "bucket": row["hashtag"],
                       "category": cats.get(row["hashtag"], ""), "video_path": video}
            try:
                r = self.http.post(f"{self.base}/reels/enqueue", json=payload, timeout=20)
            except requests.RequestException:
                self.reachable = False
                self.store.set_pipeline(sc, "downloaded", "8010 pipeline not reachable; will retry")
                return
            if r.status_code >= 400:
                self.store.set_pipeline(sc, "failed", f"8010 refused it: {r.status_code} {r.text[:200]}")
                self.log("error", f"{sc}: 8010 refused the reel ({r.status_code})")
                return
        self.reachable = True
        self.store.set_pipeline(sc, "queued", "In the 8010 queue (after any DM reels)")
        self.log("info", f"{sc}: sent to 8010 for processing ({', '.join('#' + r['hashtag'] for r in rows)})")

    def _sync(self) -> None:
        try:
            r = self.http.get(f"{self.base}/hashtag-reels", timeout=15)
            r.raise_for_status()
            rows = r.json()
        except (requests.RequestException, ValueError):
            self.reachable = False
            return
        self.reachable = True
        mine = {x["shortcode"]: x for x in self.store.pipeline_rows()}
        for x in rows:
            sc = x.get("shortcode")
            if sc not in mine:
                continue
            new = PIPE_MAP.get(x.get("status"), mine[sc].get("pipeline_status"))
            note = x.get("message") or ""
            if x.get("status") == "queued" and x.get("queue_pos"):
                note = f"Queue position {x['queue_pos']}: {note}"
            if new == "done":
                note = f"Shot detailing done ({x.get('frames') or 0} shots). Listed in 8010/8000."
            old = mine[sc]
            if new != old.get("pipeline_status") or note != (old.get("pipeline_note") or ""):
                self.store.set_pipeline(sc, new, note)
                if new != old.get("pipeline_status") and new in ("done", "failed"):
                    self.log("ok" if new == "done" else "error", f"{sc} (#{old['hashtag']}): pipeline {new}")

    def tick(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            seen: set[str] = set()
            for row in self.store.pipeline_rows(("pending",)):
                if row["shortcode"] not in seen:
                    seen.add(row["shortcode"])
                    self._download(row)
            groups: dict[str, list[dict]] = {}
            for row in self.store.pipeline_rows(("downloaded",)):
                groups.setdefault(row["shortcode"], []).append(row)
            for rows in groups.values():
                if any(r.get("video_path") for r in rows):
                    self._enqueue(rows)
            self._sync()

    # ---------- thread ----------
    def wake(self) -> None:
        self._wake.set()

    def start(self, every: float = 10.0) -> None:
        def loop():
            while not self._stop.is_set():
                try:
                    self.tick()
                except Exception as e:  # keep the thread alive
                    self.log("error", f"Pipeline link error: {type(e).__name__}: {e}")
                self._wake.wait(every)
                self._wake.clear()
        threading.Thread(target=loop, daemon=True, name="hr-pipeline").start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
