"""Reel categorization engine, self-updating workbook and mood board (see service.py)."""
from __future__ import annotations

import os
import threading
from typing import Optional

from .service import CatalogService

_service: Optional[CatalogService] = None
_lock = threading.Lock()


def get_catalog() -> CatalogService:
    global _service
    with _lock:
        if _service is None:
            from config import BASE_DIR, GROQ_API_KEY, STATIC_DIR, UPLOADS_DIR
            from api import history
            from api.routes_shots import get_service

            _service = CatalogService(
                root=BASE_DIR / "reel_catalog", static_dir=STATIC_DIR, uploads_dir=UPLOADS_DIR,
                reels_db=BASE_DIR / "instagram_pipeline" / "data" / "reels.db", api_key=GROQ_API_KEY,
                analysis=get_service, history=history,
                base_url=os.getenv("CATALOG_BASE_URL", "http://127.0.0.1:8000"))
        return _service
