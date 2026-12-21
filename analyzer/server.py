"""Local dashboard server. It can't place orders, and only this PC can open it.

python -m analyzer.server          Start it (or open the page if it's already running)
python -m analyzer.server --stop   Stop it
After you press scan on 4h, it repeats 4h after each candle. Other timeframes scan once.
Nothing scans until you press the button.
"""
import argparse
import os
import socket
import sys
import threading
import webbrowser

import requests
import uvicorn
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import alerts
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


def create_app(job, auto=None, on_stop=None):
    # Normal (not async) functions run in a separate thread, so slow file reads don't block the page.
    def home(request):
        return FileResponse(WEB / "index.html")

    def get_state(request):
        return JSONResponse(full_state(job, busy=not job.running() and is_busy(), auto=auto))

    def start_scan(request):
        # Other websites can't send this header, so they can't start scans in the background.
        if request.headers.get("x-scanner") != "dashboard":
            return JSONResponse({"detail": "Start scans from the dashboard"}, status_code=403)
        timeframe = request.query_params.get("timeframe", C.DEFAULT_TIMEFRAME)
        if timeframe not in C.TIMEFRAMES:
            return JSONResponse({"detail": "Unknown timeframe"}, status_code=400)
        if job.running() or is_busy() or not job.start(timeframe):
            return JSONResponse({"detail": "Another scan or data update is already running"}, status_code=409)
        # Only 4h repeats automatically after each candle. Other timeframes run once, when you press scan.
        if auto is not None and timeframe == C.DEFAULT_TIMEFRAME:
            auto.follow(timeframe)
        return JSONResponse({"started": True})

    def stop(request):
        # The same header check: other websites can't stop the dashboard.
        if request.headers.get("x-scanner") != "dashboard" or on_stop is None:
            return JSONResponse({"detail": "Stop the dashboard from this PC"}, status_code=403)
        on_stop()
        return JSONResponse({"stopping": True})

    return Starlette(
        routes=[Route("/", home), Route("/api/state", get_state),
                Route("/api/scan", start_scan, methods=["POST"]),
                Route("/api/stop", stop, methods=["POST"]),
                Mount("/static", StaticFiles(directory=WEB))],
        # The host check stops other websites from pointing their own address at this PC.
        middleware=[Middleware(SecurityHeaders),
                    Middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])])


def running():
    with socket.socket() as s:
        return s.connect_ex((HOST, PORT)) == 0


def stop():
    if not running():
        print("The dashboard isn't running.")
        return
    try:
        requests.post(URL + "/api/stop", headers={"X-Scanner": "dashboard"}, timeout=10)
        print("The dashboard is stopping.")
    except requests.RequestException:
        print("Couldn't stop the dashboard. Close it from Task Manager (pythonw.exe).")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stop", action="store_true", help="stop the dashboard")
    if ap.parse_args().stop:
        return stop()
    if running():  # already running, for example after a second click on the desktop icon
        webbrowser.open(URL)
        return
    if sys.stdout is None:  # started from the desktop icon, with no window: write messages to a file
        C.RESULTS.mkdir(exist_ok=True)
        sys.stdout = sys.stderr = open(C.RESULTS / "dashboard.log", "a", encoding="utf-8", buffering=1)
    job = ScanJob(telegram_alert=True)  # scans started here send the short result to Telegram
    auto = alerts.start_in_background(job)
    servers = []  # filled in below, so the stop button can reach the server
    app = create_app(job, auto, on_stop=lambda: setattr(servers[0], "should_exit", True))
    servers.append(uvicorn.Server(uvicorn.Config(app, host=HOST, port=PORT, log_level="warning")))
    server = servers[0]
    if not os.environ.get("SCANNER_NO_BROWSER"):
        threading.Timer(2, webbrowser.open, [URL]).start()
    print(f"Dashboard: {URL}\nAfter you scan, it repeats after each candle. Phone alerts: "
          f"{'on' if auto.notify else 'off (see GUIDE.md)'}.\nPress Ctrl+C to stop.", flush=True)
    server.run()


if __name__ == "__main__":
    main()
