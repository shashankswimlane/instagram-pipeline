"""Start the hashtag top-Reels tool:  python run_server.py   (default port 8020)."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

import uvicorn  # noqa: E402

import config  # noqa: E402

if __name__ == "__main__":
    uvicorn.run("app:app", host="127.0.0.1", port=config.load_settings()["port"], log_level="warning")
