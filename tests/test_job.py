"""Tests for the dashboard's scan button and the data lock."""
import json
import subprocess
import sys
import time

import pytest

from analyzer import config as C
from analyzer import job, lock, scan


@pytest.fixture(autouse=True)
def safe_files(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "DATA", tmp_path)
    monkeypatch.setattr(C, "RESULTS", tmp_path)
    monkeypatch.setattr(job, "LATEST", tmp_path / "latest.json")
    monkeypatch.setattr(job, "PROGRESS", tmp_path / "progress.json")
    monkeypatch.setattr(scan, "LATEST", tmp_path / "latest.json")


def python(code):
    return [sys.executable, "-c", code]


def test_lock_blocks_a_second_scan_and_keeps_the_saved_result():
    scan.LATEST.write_text('{"status": "NO TRADE"}')
    with lock.data_lock():
        assert lock.is_busy()
        with pytest.raises(lock.Busy):
            scan.scan_and_save(client=object())
    assert not lock.is_busy()
    assert json.loads(scan.LATEST.read_text()) == {"status": "NO TRADE"}


def test_lock_is_released_if_a_program_crashes(tmp_path):
    code = ("import sys, time, pathlib; from analyzer import config as C, lock\n"
            "C.DATA = pathlib.Path(sys.argv[1])\n"
            "with lock.data_lock():\n    print('locked', flush=True); time.sleep(60)")
    p = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], cwd=C.ROOT,
                         stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "locked"
        assert lock.is_busy()
    finally:
        # On Windows, a venv's python.exe can start a second Python program, so stop both.
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
        p.wait()
        p.stdout.close()
    deadline = time.time() + 10
    while lock.is_busy() and time.time() < deadline:
        time.sleep(0.1)
    assert not lock.is_busy()


def test_only_one_scan_starts_even_if_pressed_twice():
    j = job.ScanJob()
    assert j.start(command=python("import time; time.sleep(2)"))
    assert not j.start(command=python("pass"))
    assert j.running()
    j.proc.wait()
    assert not j.running() and j.failure() is None


def test_crash_is_shown_but_a_saved_error_is_not_shown_twice():
    j = job.ScanJob()
    j.start(command=python("raise RuntimeError('scan broke')"))
    j.proc.wait()
    assert "scan broke" in j.failure()
    job.LATEST.write_text("{}")  # the scan saved its own DATA ERROR
    assert j.failure() is None


def test_progress_handles_missing_and_broken_files():
    j = job.ScanJob()
    assert j.progress()[0] == 0
    job.PROGRESS.write_text("{broken")
    assert j.progress()[0] == 0
    job.PROGRESS.write_text('{"done": 5, "total": 10, "message": "halfway"}')
    assert j.progress() == (0.5, "halfway")
