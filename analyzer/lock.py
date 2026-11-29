"""Lets only one program change the saved market data at a time (Windows).

Windows releases the lock automatically if a program closes or crashes.
"""
import msvcrt
import time
from contextlib import contextmanager

from . import config as C
from .binance import DataError


class Busy(DataError):
    """Another scan or update is using the saved data."""


@contextmanager
def data_lock(wait=3.0):
    C.DATA.mkdir(parents=True, exist_ok=True)
    with open(C.DATA / "busy.lock", "a+b") as fh:
        deadline = time.monotonic() + wait
        while True:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise Busy("Another scan or data update is running. Try again when it finishes.") from None
                time.sleep(0.2)
        try:
            yield
        finally:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


def is_busy():
    try:
        with data_lock(wait=0):
            return False
    except Busy:
        return True
