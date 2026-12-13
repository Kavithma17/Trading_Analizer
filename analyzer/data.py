"""Download, check and save price and funding history.

python -m analyzer.data        Safe to stop and restart: it continues from saved data.
"""
import json
import os
import time

import numpy as np
import pandas as pd

from . import config as C
from .binance import BadRequest, BlockedError, Client, DataError

COLS = ["open", "high", "low", "close", "quote_volume"]


def ms(date):
    return int(pd.Timestamp(date, tz="UTC").timestamp() * 1000)


def write_atomic(path, writer):
    """Write to a temporary file first, so a crash can't leave a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    writer(tmp)
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # on Windows, this can fail while another program reads the file
            if attempt == 19:
                raise
            time.sleep(0.1)


def write_json(path, obj):
    write_atomic(path, lambda p: p.write_text(json.dumps(obj, indent=2), encoding="utf-8"))


def check_klines(df, symbol, bar_ms=C.BAR_MS):
    """Raise DataError if any candle is impossible. Index = candle open time in ms."""
    if df.empty:
        return df
    if not df.index.is_unique or not df.index.is_monotonic_increasing:
        raise DataError(f"{symbol}: duplicate or out-of-order candles")
    if (df.index.to_numpy() % bar_ms != 0).any():
        raise DataError(f"{symbol}: candle times are not on the candle grid")
    if not np.isfinite(df[COLS].to_numpy()).all() or (df[["open", "high", "low", "close"]] <= 0).any().any():
        raise DataError(f"{symbol}: invalid prices")
    bad = (df.high < df[["open", "close", "low"]].max(axis=1)) | (df.low > df[["open", "close"]].min(axis=1))
    if bad.any() or (df.quote_volume < 0).any():
        raise DataError(f"{symbol}: impossible candle")
    return df


def load_klines(symbol, timeframe=C.DEFAULT_TIMEFRAME):
    path = C.klines_dir(timeframe) / f"{symbol}.parquet"
    if not path.exists():
        return pd.DataFrame(columns=COLS, index=pd.Index([], dtype="int64", name="open_time"), dtype=float)
    return pd.read_parquet(path)


def load_funding(symbol):
    path = C.FUNDING / f"{symbol}.parquet"
    if not path.exists():
        return pd.Series(dtype=float, index=pd.Index([], dtype="int64", name="time"), name="rate")
    return pd.read_parquet(path)["rate"]


def update_klines(client, symbol, now, onboard=0, timeframe=C.DEFAULT_TIMEFRAME):
    """Add only CLOSED candles to the saved history.

    The default timeframe keeps the full history for the backtest. The others only start
    LIVE_HISTORY_DAYS back, because they're only used for live scans.
    """
    bar_ms = C.TIMEFRAMES[timeframe]
    old = load_klines(symbol, timeframe)
    first = ms(C.HISTORY_START) if timeframe == C.DEFAULT_TIMEFRAME else now - C.LIVE_HISTORY_DAYS * C.DAY_MS
    start = int(old.index[-1]) + bar_ms if len(old) else max(first, int(onboard))
    rows = []
    while start + bar_ms <= now:
        page = client.klines(symbol, timeframe, start)
        if not page:
            break
        rows += [r for r in page if int(r[0]) + bar_ms <= now]
        following = int(page[-1][0]) + bar_ms
        if following <= start:
            raise DataError(f"{symbol}: candle download is not moving forward")
        start = following
        if len(page) < 1500:
            break
    if not rows:
        return old
    new = pd.DataFrame(
        [[float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7])] for r in rows],
        columns=COLS, index=pd.Index([int(r[0]) for r in rows], dtype="int64", name="open_time"))
    df = check_klines(pd.concat([old, new]) if len(old) else new, symbol, bar_ms)
    write_atomic(C.klines_dir(timeframe) / f"{symbol}.parquet", df.to_parquet)
    return df


def update_funding(client, symbol, now, onboard=0):
    old = load_funding(symbol)
    start = int(old.index[-1]) + 1 if len(old) else max(ms(C.HISTORY_START), int(onboard))
    times, rates = [], []
    while start <= now:
        page = client.funding(symbol, start)
        if not page:
            break
        times += [int(r["fundingTime"]) for r in page]
        rates += [float(r["fundingRate"]) for r in page]
        following = int(page[-1]["fundingTime"]) + 1
        if following <= start:
            raise DataError(f"{symbol}: funding download is not moving forward")
        start = following
        if len(page) < 1000:
            break
    if not times:
        return old
    new = pd.Series(rates, index=pd.Index(times, dtype="int64", name="time"), name="rate")
    out = pd.concat([old, new]) if len(old) else new
    if not out.index.is_unique or not out.index.is_monotonic_increasing or not np.isfinite(out).all():
        raise DataError(f"{symbol}: invalid funding history")
    write_atomic(C.FUNDING / f"{symbol}.parquet", out.to_frame().to_parquet)
    return out


def ever_liquid(df):
    """Was this coin ever liquid enough to trade? Funding is only needed if so."""
    if len(df) < C.MIN_HISTORY_DAYS * 6:
        return False
    daily = df.quote_volume.groupby(df.index // C.DAY_MS).sum()
    return bool((daily.rolling(30).median() >= C.MIN_MEDIAN_VOLUME).any())


def main():
    client = Client()
    now = client.server_time()
    symbols = client.symbols()
    report = {"server_time": now, "symbols": len(symbols), "kline_errors": {},
              "funding_errors": {}, "no_candles": [], "missing_bars": {},
              "settling": [s for s, i in symbols.items() if i["status"] == "SETTLING"]}
    liquid = []
    print(f"{len(symbols)} contracts. Step 1 of 2: candles", flush=True)
    for n, (s, info) in enumerate(symbols.items(), 1):
        try:
            df = update_klines(client, s, now, info["onboardDate"])
            if df.empty:
                report["no_candles"].append(s)
            else:
                gap = int((df.index[-1] - df.index[0]) // C.BAR_MS + 1 - len(df))
                if gap:
                    report["missing_bars"][s] = gap
                if ever_liquid(df):
                    liquid.append(s)
        except BlockedError:
            raise
        except (BadRequest, DataError) as e:
            report["kline_errors"][s] = str(e)
        if n % 25 == 0 or n == len(symbols):
            print(f"  candles {n}/{len(symbols)}, liquid {len(liquid)}, "
                  f"errors {len(report['kline_errors'])}", flush=True)

    print(f"Step 2 of 2: funding for {len(liquid)} coins that were ever liquid", flush=True)
    for n, s in enumerate(liquid, 1):
        try:
            if update_funding(client, s, now, symbols[s]["onboardDate"]).empty:
                report["funding_errors"][s] = "no funding history"
        except BlockedError:
            raise
        except (BadRequest, DataError) as e:
            report["funding_errors"][s] = str(e)
        if n % 25 == 0 or n == len(liquid):
            print(f"  funding {n}/{len(liquid)}, errors {len(report['funding_errors'])}", flush=True)

    report["ever_liquid"] = liquid
    write_json(C.DATA / "download_report.json", report)
    print("DONE. Settling:", len(report["settling"]), "| no candles:", len(report["no_candles"]),
          "| candle errors:", len(report["kline_errors"]), "| funding errors:", len(report["funding_errors"]),
          "| coins with missing bars:", len(report["missing_bars"]))


if __name__ == "__main__":
    main()
