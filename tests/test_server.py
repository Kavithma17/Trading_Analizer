"""Tests for the dashboard server, using a real local server and a fake scan."""
import socket
import threading
import time

import pytest
import requests
import uvicorn

from analyzer import server


class FakeJob:
    def __init__(self):
        self.active, self.starts, self.timeframe, self.stopped = False, 0, None, []

    def running(self):
        return self.active

    def start(self, timeframe="4h"):
        self.active, self.starts, self.timeframe = True, self.starts + 1, timeframe
        return True

    def failure(self):
        return None

    def progress(self):
        return 0.5, "halfway"


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setattr(server, "is_busy", lambda: False)
    job = FakeJob()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    srv = uvicorn.Server(uvicorn.Config(server.create_app(job, on_stop=lambda: job.stopped.append(1)), log_level="error"))
    thread = threading.Thread(target=srv.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not srv.started and time.time() < deadline:
        time.sleep(0.05)
    assert srv.started
    yield f"http://127.0.0.1:{sock.getsockname()[1]}", job
    srv.should_exit = True
    thread.join(10)
    sock.close()


def test_pages_load_with_security_headers(site):
    url, _ = site
    for path in ("/", "/static/app.js", "/static/style.css", "/static/icon.svg", "/api/state"):
        r = requests.get(url + path, timeout=20)
        assert r.status_code == 200, path
        assert "default-src 'self'" in r.headers["content-security-policy"]
        assert r.headers["cache-control"] == "no-store"
    assert requests.get(url + "/static/../.env", timeout=20).status_code == 404
    assert requests.get(url + "/static/%2e%2e/.env", timeout=20).status_code == 404


def test_other_websites_cannot_start_a_scan_or_read_results(site):
    url, job = site
    assert requests.post(url + "/api/scan", timeout=20).status_code == 403
    assert requests.get(url + "/api/scan", timeout=20).status_code == 405
    r = requests.options(url + "/api/scan", timeout=20, headers={
        "Origin": "https://bad.example", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "x-scanner"})
    assert "access-control-allow-origin" not in r.headers
    assert requests.get(url + "/api/state", headers={"Host": "bad.example"}, timeout=20).status_code == 400
    assert job.starts == 0


def test_button_starts_one_scan_and_hides_older_results(site):
    url, job = site
    headers = {"X-Scanner": "dashboard"}
    assert requests.post(url + "/api/scan", headers=headers, timeout=20).status_code == 200
    assert requests.post(url + "/api/scan", headers=headers, timeout=20).status_code == 409
    assert job.starts == 1
    s = requests.get(url + "/api/state", timeout=20).json()
    assert s["running"] and s["scan"] is None and s["progress"]["message"] == "halfway"
    assert job.timeframe == "4h" and s["scan_timeframe"] == "4h"


def test_button_scans_the_chosen_timeframe(site):
    url, job = site
    headers = {"X-Scanner": "dashboard"}
    assert requests.post(url + "/api/scan?timeframe=2h", headers=headers, timeout=20).status_code == 400
    assert job.starts == 0
    assert requests.post(url + "/api/scan?timeframe=15m", headers=headers, timeout=20).status_code == 200
    s = requests.get(url + "/api/state", timeout=20).json()
    assert job.timeframe == "15m" and s["scan_timeframe"] == "15m"
    assert set(s["timing"]) == {"15m", "1h", "4h", "1d"}



def test_only_the_dashboard_can_stop_the_server(site):
    url, job = site
    assert requests.post(url + "/api/stop", timeout=20).status_code == 403 and not job.stopped
    assert requests.post(url + "/api/stop", headers={"X-Scanner": "dashboard"}, timeout=20).status_code == 200
    assert job.stopped
