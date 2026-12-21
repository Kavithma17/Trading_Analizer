"""Runs the dashboard's scan as a separate program.

The scan keeps going if the browser is refreshed or closed, and always uses the latest code.
"""
import json
import subprocess
import sys
import threading
import time

from . import config as C
from .scan import LATEST, PROGRESS


class ScanJob:
    """One of these is shared by every browser window that has the dashboard open."""

    def __init__(self, telegram_alert=False):
        self.telegram_alert = telegram_alert  # the scan sends its short result to the Telegram channel
        self.proc = None
        self.started = 0.0
        self.timeframe = C.DEFAULT_TIMEFRAME
        self._lock = threading.Lock()

    @property
    def log(self):
        return C.RESULTS / "scan_output.log"

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self, timeframe=C.DEFAULT_TIMEFRAME, command=None):
        """Start a scan on this candle timeframe. Returns False if one is already running."""
        if timeframe not in C.TIMEFRAMES:
            raise ValueError(f"Unknown timeframe: {timeframe}")
        with self._lock:
            if self.running():
                return False
            self.timeframe = timeframe
            C.RESULTS.mkdir(exist_ok=True)
            PROGRESS.unlink(missing_ok=True)
            self.started = time.time()
            default = [sys.executable, "-X", "utf8", "-u", "-m", "analyzer.scan", "--timeframe", timeframe]
            if self.telegram_alert:
                default.append("--telegram-alert")
            with open(self.log, "wb") as out:
                self.proc = subprocess.Popen(
                    command or default,
                    cwd=C.ROOT,
                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW)
            return True

    def progress(self):
        """Return (fraction done, message)."""
        try:
            p = json.loads(PROGRESS.read_text(encoding="utf-8"))
            return min(p["done"] / max(p["total"], 1), 1.0), p["message"]
        except (OSError, ValueError, KeyError):
            return 0.0, "Connecting to Binance..."

    def failure(self):
        """If the last scan ended without saving a result, return the end of its log."""
        if self.proc is None or self.running() or self.proc.returncode == 0:
            return None
        if LATEST.exists() and LATEST.stat().st_mtime >= self.started:
            return None  # the saved result already explains the problem (DATA ERROR)
        return self.log.read_text(encoding="utf-8", errors="replace")[-1500:]
