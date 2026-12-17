import logging

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

from config import BASE_DIR, STATIC_DIR, UPLOADS_DIR
from api import api_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class NoCacheStaticFiles(StaticFiles):
    """Browsers must revalidate static files, so a code change is never hidden by a stale cached copy."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app = FastAPI(
    title="Groq AI Video Intelligence Studio",
    description="Full-length Multimodal Video Analysis & AI Video Generation API powered by Groq and OpenCV.",
    version="2.0.0"
)

# Register API Routes
app.include_router(api_router)

# Mount Static Files & Video Uploads
app.mount("/static", NoCacheStaticFiles(directory=STATIC_DIR), name="static")

@app.on_event("startup")
def _start_catalog() -> None:
    """Reel categorization: worker, upload submitter and the scheduled sweep."""
    from catalog import get_catalog
    get_catalog().start()


@app.get("/")
async def serve_index():
    """Serves the main application web interface."""
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})

@app.get("/uploads/{filename}")
async def serve_uploaded_video(filename: str):
    """Serves uploaded MP4 video files for local player preview."""
    # Only plain file names inside uploads/: a backslash or ".." must not reach other folders (.env).
    root = UPLOADS_DIR.resolve()
    file_path = (UPLOADS_DIR / filename).resolve()
    if file_path.parent != root or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Video file not found.")
    return FileResponse(file_path)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
