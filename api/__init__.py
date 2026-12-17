from fastapi import APIRouter
from .routes_video import router as video_router
from .routes_chat import router as chat_router
from .routes_shots import router as shots_router
from .routes_instagram import router as instagram_router
from .routes_history import router as history_router
from .routes_processing import router as processing_router
from .routes_catalog import router as catalog_router

api_router = APIRouter()
api_router.include_router(video_router)
api_router.include_router(chat_router)
api_router.include_router(shots_router)
api_router.include_router(instagram_router)
api_router.include_router(history_router)
api_router.include_router(processing_router)
api_router.include_router(catalog_router)

__all__ = ["api_router"]
