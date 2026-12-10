"""
Start the pipeline on 127.0.0.1:8010 with a selector event loop (avoids the
Windows Proactor-loop socket errors seen under load).

    .venv\\Scripts\\python.exe run_server.py
"""
import asyncio

import uvicorn

if __name__ == "__main__":
    config = uvicorn.Config("app:app", host="127.0.0.1", port=8010, loop="none")
    server = uvicorn.Server(config)
    asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop)
