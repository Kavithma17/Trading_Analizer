"""Tiny trigger server so an outside scheduler (cron-job.org) can start the 4h scan.

python -m analyzer.trigger            Start it (listens on 127.0.0.1:8766; a tunnel such as ngrok forwards to it)
python -m analyzer.trigger --run-now  Backup for Task Scheduler: run the scan now, unless one is running or this
                                      4h candle was already scanned (so Telegram never gets it twice), then exit

POST /run-scan   needs the header  Authorization: Bearer <TRIGGER_TOKEN from .env>
                 starts: analyzer.scan --timeframe 4h --telegram-alert  (in the background)
                 202 = started, 403 = wrong/missing token,
                 200 = skipped: a scan is running, or this 4h candle was already scanned
                       (for example by the Task Scheduler backup), so Telegram never gets it twice
GET  /health     returns {"ok": true}, with no details. Use it to test the tunnel.

It can't place orders and can't run anything except that one scan command.
"""
import hmac
import json
import subprocess
import sys
import threading
import time
from datetime import datetime

import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import config as C
from .lock import is_busy
from .review import setting

HOST, PORT = "127.0.0.1", 8766  # local only: the tunnel is the one way in from the internet
MIN_TOKEN_LENGTH = 32
SCAN_COMMAND = [sys.executable, "-u", "-m", "analyzer.scan", "--timeframe", "4h", "--telegram-alert"]
LOG = C.RESULTS / "trigger.log"
SCAN_LOG = C.RESULTS / "trigger_scan.log"

_child = None                 # the scan process this server started, if any
_child_guard = threading.Lock()


def log(message):
    C.RESULTS.mkdir(exist_ok=True)
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {message}"
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(line, flush=True)


def token_ok(request, token):
    given = request.headers.get("authorization", "")
    expected = f"Bearer {token}"
    # compare_digest takes the same time whether the guess is close or not
    return hmac.compare_digest(given.encode(), expected.encode())


def already_scanned_this_candle():
    """True if latest_scan.json holds a 4h scan made after the most recent 4h candle closed."""
    try:
        latest = json.loads((C.RESULTS / "latest_scan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    last_close = int(time.time() * 1000) // C.BAR_MS * C.BAR_MS  # 4h candles close at 00, 04, ... UTC
    return latest.get("timeframe") == "4h" and int(latest.get("scanned_at") or 0) >= last_close


def start_scan():
    """Start the scan in the background. Returns None if started, otherwise why it was skipped."""
    global _child
    with _child_guard:
        if (_child is not None and _child.poll() is None) or is_busy():
            return "a scan is already running"
        if already_scanned_this_candle():
            return "this 4h candle was already scanned"
        C.RESULTS.mkdir(exist_ok=True)
        out = open(SCAN_LOG, "a", encoding="utf-8")
        out.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} scan started by trigger =====\n")
        out.flush()
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        _child = subprocess.Popen(SCAN_COMMAND, cwd=C.ROOT, stdout=out, stderr=subprocess.STDOUT,
                                  creationflags=flags)
        out.close()  # the child process keeps its own copy of the file handle
        return None


def create_app(token):
    def health(request):
        return JSONResponse({"ok": True})

    def run_scan(request):
        if not token_ok(request, token):
            log("refused: wrong or missing token")
            return JSONResponse({"detail": "forbidden"}, status_code=403)
        skipped = start_scan()
        if skipped:
            log(f"skipped: {skipped}")
            return JSONResponse({"started": False, "detail": skipped}, status_code=200)
        log("started 4h scan")
        return JSONResponse({"started": True}, status_code=202)

    return Starlette(routes=[Route("/health", health),
                             Route("/run-scan", run_scan, methods=["POST"])])


def run_now():
    """Task Scheduler backup: same duplicate checks as /run-scan, then wait for the scan to finish."""
    skipped = start_scan()
    if skipped:
        log(f"backup task skipped: {skipped}")
        return 0
    log("backup task started 4h scan")
    code = _child.wait()
    log(f"backup task scan finished (exit code {code})")
    return code


def main():
    if sys.stdout is None:  # started by Task Scheduler with pythonw (no window): write messages to a file
        C.RESULTS.mkdir(exist_ok=True)
        sys.stdout = sys.stderr = open(C.RESULTS / "trigger_server.log", "a", encoding="utf-8", buffering=1)
    if "--run-now" in sys.argv[1:]:
        sys.exit(run_now())
    token = setting("TRIGGER_TOKEN")
    if not token or len(token) < MIN_TOKEN_LENGTH:
        sys.exit(f"Set TRIGGER_TOKEN in .env to a random secret of at least {MIN_TOKEN_LENGTH} characters.")
    log(f"trigger server listening on http://{HOST}:{PORT}")
    uvicorn.run(create_app(token), host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
