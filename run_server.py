"""
Start the Inhouse API on 127.0.0.1:8000 with a selector event loop.

On Windows, Python's default Proactor loop can crash uvicorn's accept loop with
"[WinError 64] The specified network name is no longer available" when a client
drops a connection mid-request; after that the port stops answering. The
selector loop does not have this problem.

    .venv\\Scripts\\python.exe run_server.py
"""
import asyncio

import uvicorn

if __name__ == "__main__":
    config = uvicorn.Config("app:app", host="127.0.0.1", port=8000, loop="none", timeout_keep_alive=30)
    server = uvicorn.Server(config)
    asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop)
