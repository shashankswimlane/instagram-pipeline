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
        self.data: dict[str, Any] = {"records": {}, "taxonomy": tx.seed(), "log": [], "workbook_mtime": 0.0,
                                     "taxonomy_rev": tx.TAXONOMY_REVISION}
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                loaded.setdefault("taxonomy_rev", 1)  # files from before revisions were tracked
                self.data.update(loaded)
            except (OSError, ValueError):
                bad = path.with_name(path.stem + f"_unreadable_{datetime.now():%Y%m%d_%H%M%S}.json")
                path.rename(bad)  # keep it for inspection, start fresh
        self._merge_seed_categories()
        self._apply_taxonomy_revision()
        self.save()

    def _merge_seed_categories(self) -> None:
        """Add seed categories the saved taxonomy does not have yet (e.g. a new one after an update).

        Rejected/edited categories are already in the file, so they are matched by key and never overwritten.
        """
        have = {tx.key(c["category"], c["subcategory"]) for c in self.categories}
        for cat in tx.seed():
            if tx.key(cat["category"], cat["subcategory"]) not in have:
                self.categories.append(cat)

    def _apply_taxonomy_revision(self) -> None:
        """Retire categories a taxonomy revision replaced (once). Retired = status Rejected, so the
        engine no longer offers them, but reels and history that used them still resolve."""
        if self.data.get("taxonomy_rev", 1) >= tx.TAXONOMY_REVISION:
            return
        seed = {(c["category"], c["subcategory"]): c for c in tx.seed()}
        for c in self.categories:
            fresh = seed.get((c["category"], c["subcategory"]))
            if fresh and (c["category"], c["subcategory"]) in tx.REFRESHED:
                c.update({k: fresh[k] for k in ("description", "defining", "supporting")})
            moved = tx.RETIRED.get((c["category"], c["subcategory"]))
            if moved and c.get("status") != "Rejected":
                c["status"] = "Rejected"
                c["description"] = f"Retired {now()[:10]}: now {moved}. " + (c.get("description") or "")
        # the workbook on disk still shows the old statuses; don't read them back over this change
        self.data["skip_category_harvest"] = True
        old = self.data.get("taxonomy_rev", 1)
        notes = [tx.REVISION_NOTES[r] for r in range(old + 1, tx.TAXONOMY_REVISION + 1) if r in tx.REVISION_NOTES]
        self.data.setdefault("log", []).append({"time": now(), "action": "Taxonomy revised", "reel": "",
                                                "detail": "; ".join(notes)})
        self.data["taxonomy_rev"] = tx.TAXONOMY_REVISION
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
