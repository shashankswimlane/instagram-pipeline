"""Persistent state of the reel catalog: records, taxonomy and the update log (one JSON file).

The workbook is generated from this file, and manual edits made in the workbook are read back
into it before every write, so neither side loses anything.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from . import taxonomy as tx


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class CatalogStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.RLock()
        self.data: dict[str, Any] = {"records": {}, "taxonomy": tx.seed(), "log": [], "workbook_mtime": 0.0}
        if path.is_file():
            try:
                self.data.update(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                bad = path.with_name(path.stem + f"_unreadable_{datetime.now():%Y%m%d_%H%M%S}.json")
                path.rename(bad)  # keep it for inspection, start fresh
        self.save()

    # ------------------------------------------------------------------ io
    def save(self) -> None:
        with self.lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=1, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)

    # ------------------------------------------------------------- records
    @property
    def records(self) -> dict[str, dict[str, Any]]:
        return self.data["records"]

    @property
    def categories(self) -> list[dict[str, Any]]:
        return self.data["taxonomy"]

    def find_by_sha(self, sha: str) -> str | None:
        if not sha:
            return None
        for rid, rec in self.records.items():
            if rec.get("sha") and rec["sha"][:16] == sha[:16]:
                return rid
        return None

    def upsert(self, rid: str, **fields: Any) -> dict[str, Any]:
        with self.lock:
            rec = self.records.setdefault(rid, {"reel_id": rid, "date_added": now(), "manual": {}})
            rec.update(fields)
            rec["updated_at"] = now()
            self.save()
            return rec

    def log(self, action: str, reel: str = "", detail: str = "") -> None:
        with self.lock:
            self.data["log"].append({"time": now(), "action": action, "reel": reel, "detail": detail[:500]})
            self.data["log"] = self.data["log"][-2000:]
            self.save()

    # ------------------------------------------------------------ taxonomy
    def category(self, cat: str, sub: str) -> dict[str, Any] | None:
        k = tx.key(cat, sub)
        return next((c for c in self.categories if tx.key(c["category"], c["subcategory"]) == k), None)

    def add_proposal(self, proposal: dict[str, Any], reel: str) -> dict[str, Any]:
        with self.lock:
            existing = self.category(proposal["category"], proposal["subcategory"])
            if existing:
                return existing
            entry = dict(proposal, status=tx.PROPOSED, source=f"Suggested by the engine for reel {reel}", added=now())
            self.categories.append(entry)
            self.save()
        self.log("New category suggested", reel, f"{proposal['category']} > {proposal['subcategory']}")
        return entry
