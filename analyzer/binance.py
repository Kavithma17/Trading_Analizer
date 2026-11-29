"""Read-only client for Binance's PUBLIC futures data. No API key, no orders."""
import time

import requests

from . import config as C


class DataError(RuntimeError):
    """Data is missing, invalid or out of date. Never give a signal after this."""


class BlockedError(DataError):
    """Binance refused access. Stop: don't retry or try to get around it."""


class BadRequest(DataError):
    """Binance rejected this request, for example an unknown symbol."""


class Client:
    SOFT_WEIGHT_LIMIT = 1800  # Binance's limit was 2400 per minute when built
    FUNDING_GAP_S = 0.7       # funding history has its own limit (500 per 5 min)

    def __init__(self, retries=6):
        self.http = requests.Session()
        self.retries = retries
        self._last_funding = 0.0

    def get(self, path, **params):
        error = "unknown error"
        for attempt in range(self.retries):
            try:
                r = self.http.get(C.BASE_URL + path, params=params, timeout=(10, 60))
            except requests.RequestException as e:
                error = type(e).__name__
                time.sleep(min(2 ** attempt, 30))
                continue

            if r.status_code in (403, 418, 451):
                raise BlockedError(f"Binance refused access (HTTP {r.status_code}): {r.text[:200]}")
            if r.status_code == 429:
                error = "rate limited (HTTP 429)"
                time.sleep(max(float(r.headers.get("Retry-After") or 0), 30))
                continue
            if 400 <= r.status_code < 500:
                raise BadRequest(f"{path} {params}: HTTP {r.status_code} {r.text[:200]}")
            if r.status_code >= 500:
                error = f"HTTP {r.status_code}"
                time.sleep(min(2 ** attempt, 30))
                continue

            try:
                body = r.json()
            except ValueError:  # cut-off response: never use partial data
                error = "incomplete response"
                time.sleep(min(2 ** attempt, 30))
                continue

            if int(r.headers.get("X-MBX-USED-WEIGHT-1M") or 0) > self.SOFT_WEIGHT_LIMIT:
                time.sleep(61 - time.time() % 60)  # wait for the next minute
            return body
        raise DataError(f"{path} {params} failed after {self.retries} tries: {error}")

    def server_time(self):
        return int(self.get("/fapi/v1/time")["serverTime"])

    def symbols(self):
        """Crypto USDT perpetuals, including contracts being settled/delisted."""
        info = self.get("/fapi/v1/exchangeInfo")
        return {
            s["symbol"]: s for s in info["symbols"]
            if s["contractType"] == "PERPETUAL" and s["quoteAsset"] == "USDT"
            and s.get("underlyingType") == "COIN"
            and s["status"] in ("TRADING", "SETTLING")
        }

    def klines(self, symbol, interval, start, end=None, limit=1500):
        params = dict(symbol=symbol, interval=interval, startTime=int(start), limit=limit)
        if end is not None:
            params["endTime"] = int(end)
        return self.get("/fapi/v1/klines", **params)

    def funding(self, symbol, start):
        wait = self.FUNDING_GAP_S - (time.monotonic() - self._last_funding)
        if wait > 0:
            time.sleep(wait)
        self._last_funding = time.monotonic()
        return self.get("/fapi/v1/fundingRate", symbol=symbol, startTime=int(start), limit=1000)
