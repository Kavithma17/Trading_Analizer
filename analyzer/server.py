"""Local dashboard server. It can't place orders, and only this PC can open it.

python -m analyzer.server
"""
import os
import socket
import threading
import webbrowser

import uvicorn
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import config as C
from .job import ScanJob
from .lock import is_busy
from .state import full_state

HOST, PORT = "127.0.0.1", 8765  # 127.0.0.1 means other devices can't connect
URL = f"http://localhost:{PORT}"
WEB = C.ROOT / "web"
HEADERS = [(k.encode(), v.encode()) for k, v in {
    "content-security-policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "cache-control": "no-store",
}.items()]


class SecurityHeaders:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), *HEADERS]
            await send(message)
        await self.app(scope, receive, send_with_headers if scope["type"] == "http" else send)


def create_app(job):
    # Normal (not async) functions run in a separate thread, so slow file reads don't block the page.
    def home(request):
        return FileResponse(WEB / "index.html")

    def get_state(request):
        return JSONResponse(full_state(job, busy=not job.running() and is_busy()))

    def start_scan(request):
        # Other websites can't send this header, so they can't start scans in the background.
        if request.headers.get("x-scanner") != "dashboard":
            return JSONResponse({"detail": "Start scans from the dashboard"}, status_code=403)
        timeframe = request.query_params.get("timeframe", C.DEFAULT_TIMEFRAME)
        if timeframe not in C.TIMEFRAMES:
            return JSONResponse({"detail": "Unknown timeframe"}, status_code=400)
        if job.running() or is_busy() or not job.start(timeframe):
            return JSONResponse({"detail": "Another scan or data update is already running"}, status_code=409)
        return JSONResponse({"started": True})

    return Starlette(
        routes=[Route("/", home), Route("/api/state", get_state),
                Route("/api/scan", start_scan, methods=["POST"]),
                Mount("/static", StaticFiles(directory=WEB))],
        # The host check stops other websites from pointing their own address at this PC.
        middleware=[Middleware(SecurityHeaders),
                    Middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])])


def main():
    with socket.socket() as s:
        in_use = s.connect_ex((HOST, PORT)) == 0
    if in_use:
        raise SystemExit(f"Port {PORT} is already in use. If the dashboard is already open, go to {URL}")
    if not os.environ.get("SCANNER_NO_BROWSER"):
        threading.Timer(2, webbrowser.open, [URL]).start()
    print(f"Dashboard: {URL}\nKeep this window open. Press Ctrl+C to stop.", flush=True)
    uvicorn.run(create_app(ScanJob()), host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
