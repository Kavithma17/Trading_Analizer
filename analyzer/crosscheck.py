"""Cross-check Python's coins. This can't change the scan or open trades.

1. Python runs the same checks on every coin it chose.
2. Gemini gives an opinion on those coins. It's shown separately and never counts as a check.

Two more checks, signal age and backtest approval, run each time the results are shown
(see state.py), because they can change after the scan.
"""
import json
import time

import numpy as np

from . import config as C
from . import scan
from . import strategy as S
from .binance import BlockedError, Client, DataError
from .data import check_klines, load_klines, update_funding, write_json
from .lock import data_lock
from .review import DEFAULT_MODEL, ReviewError, ask_gemini, check_numbers, setting

OPINIONS = ("AGREE", "DISAGREE", "UNSURE")
CANDLES = 50  # closed candles sent to Gemini for each timeframe
SCHEMA = {
    "type": "object",
    "properties": {"reviews": {"type": "array", "items": {
        "type": "object",
        "properties": {"symbol": {"type": "string"},
                       "opinion": {"type": "string", "enum": list(OPINIONS)},
                       "reason": {"type": "string"}},
        "required": ["symbol", "opinion", "reason"]}}},
    "required": ["reviews"],
}
PROMPT = """You are reviewing paper-trading ideas chosen by a separate program. No real orders will be
placed. For each one, decide whether the closed candles below support its direction over the next
7 days: AGREE, DISAGREE or UNSURE. Be critical, and use UNSURE if the data is mixed. If
"has_signal" is false, it's only being watched, so judge the direction the program is watching for.
Use only this data, not your memory. Don't promise profit, give a chance of winning, or suggest
different prices. Return exactly one review for each symbol. In each reason, use at most 2 short
sentences in simple English and say what the data shows.

IDEAS AND DATA:
"""


def result_file():
    return C.RESULTS / "crosscheck.json"


def entry_checks(f, side, params, timeframe=C.DEFAULT_TIMEFRAME):
    """The trading rules from strategy.signals, shown one by one for the last closed candle.

    Tests make sure that these all pass exactly when strategy.signals gives a signal.
    """
    x, prev = f.iloc[-1], f.iloc[-2]
    atr_pct = x.atr / x.close
    gap = abs(x.ema_fast - x.ema_slow) / x.ema_slow
    with_trend = side * (x.d_close - x.ema_slow) > 0 and side * (x.ema_fast - x.ema_slow) > 0
    kind = params["kind"]
    out = [
        (f"At least {C.MIN_HISTORY_DAYS} days of price history", x.days >= C.MIN_HISTORY_DAYS),
        ("Enough trading volume over 30 days", x.median_volume >= C.MIN_MEDIAN_VOLUME),
        ("Price movement (volatility) within limits", C.MIN_ATR_PCT <= atr_pct <= C.MAX_ATR_PCT
         and params["stop_atr"] * atr_pct <= C.MAX_STOP_PCT),
    ]
    if kind == "breakout":
        recent = f.iloc[-params["breakout"] - 1:-1]
        complete = len(recent) == params["breakout"] and recent[["high", "low"]].notna().all().all()
        broke = complete and (x.close > recent.high.max() if side > 0 else x.close < recent.low.min())
        out += [("Daily trend matches the direction", with_trend),
                (f"{timeframe} candle closed past its recent high or low", broke),
                (f"{timeframe} volume at least {C.MIN_VOLUME_RATIO}x average", x.volume_ratio >= C.MIN_VOLUME_RATIO)]
    elif kind == "pullback":
        level = params["rsi"] if side > 0 else 100 - params["rsi"]
        out += [("Daily trend matches the direction", with_trend),
                ("RSI recovered after a pullback", side * (prev.rsi - level) < 0 and side * (x.rsi - level) >= 0),
                (f"{timeframe} volume data is available", np.isfinite(x.volume_ratio))]
    elif kind == "reversion":
        band, band_prev = (r.bb_mid - side * params["band"] * r.bb_std for r in (x, prev))
        out += [("No strong daily trend", gap < C.MAX_RANGE_GAP),
                ("Price closed back inside its Bollinger Bands",
                 side * (prev.close - band_prev) < 0 and side * (x.close - band) >= 0),
                (f"{timeframe} volume data is available", np.isfinite(x.volume_ratio))]
    else:
        raise ValueError(f"Unknown strategy: {kind}")
    out.append(("Funding cost is low enough", side * x.funding_24h <= C.MAX_DAILY_FUNDING_COST))
    return out


def trade_checks(f, idea, side, params, book, tick, equity, timeframe=C.DEFAULT_TIMEFRAME):
    """Check the live price, and the idea's own stop, target and size."""
    x = f.iloc[-1]
    bid, ask = float(book["bidPrice"]), float(book["askPrice"])
    if bid <= 0 or ask < bid:
        raise DataError("the bid/ask prices aren't valid")
    live = ask if side > 0 else bid
    stop_dist = params["stop_atr"] * x.atr
    target_dist = params["target_r"] * stop_dist

    def close_to(actual, expected):  # allows for price rounding and small differences
        return abs(actual - expected) <= 0.05 * expected + tick
    return [
        ("Bid/ask spread is small enough", (ask - bid) / ((ask + bid) / 2) * 1e4 <= C.LIVE_MAX_SPREAD_BPS),
        (f"Price hasn't moved too far since the {timeframe} close", abs(live - x.close) <= C.LIVE_MAX_DRIFT_ATR * x.atr),
        ("Stop and target match the backtested rules",
         close_to(side * (idea["entry"] - idea["stop"]), stop_dist)
         and close_to(side * (idea["target"] - idea["entry"]), target_dist)),
        ("Position size and planned loss within limits", not check_numbers(idea, equity)),
    ]


def check_idea(client, info, idea, params, bar_close, equity, now, timeframe=C.DEFAULT_TIMEFRAME):
    """Return {"checks": [...]}, or {"error": why} if the coin couldn't be checked."""
    sym, side = idea["symbol"], 1 if idea["side"] == "LONG" else -1
    bar_ms = C.TIMEFRAMES[timeframe]
    try:
        if sym not in info:
            raise DataError("this coin isn't available")
        k = check_klines(load_klines(sym, timeframe), sym, bar_ms)  # already updated by the scan that just finished
        k = k[k.index + bar_ms <= bar_close]
        if len(k) < 2 or int(k.index[-1]) + bar_ms != bar_close:
            raise DataError(f"the scan's {timeframe} candle is missing")
        grid = S.to_grid(S.trim_dead(k), bar_ms)
        if len(grid) < 2 or int(grid.index[-1]) + bar_ms != bar_close:
            raise DataError(f"there was no trading in the scan's {timeframe} candle")
        fund = update_funding(client, sym, now, info[sym]["onboardDate"])
        if fund.empty or now - int(fund.index[-1]) > 9 * 3_600_000:
            raise DataError("funding data is out of date")
        f = S.features(grid, fund, bar_ms)
        tick = next(float(x["tickSize"]) for x in info[sym]["filters"] if x["filterType"] == "PRICE_FILTER")
        book = client.get("/fapi/v1/ticker/bookTicker", symbol=sym)
        rows = (entry_checks(f, side, params, timeframe)
                + trade_checks(f, idea, side, params, book, tick, equity, timeframe))
        return {"side": idea["side"], "checks": [{"name": n, "ok": bool(ok)} for n, ok in rows]}
    except BlockedError:
        raise
    except (DataError, KeyError, ValueError, StopIteration) as e:
        return {"side": idea["side"], "error": str(e)[:200] or "the data isn't available"}


def closed_candles(client, symbol, interval):
    """The newest closed candles. Raises DataError if any are missing."""
    step = {"1h": 1, "4h": 4, "1d": 24}[interval] * 3_600_000
    last_open = client.server_time() // step * step - step  # the newest candle that has closed
    first_open = last_open - (CANDLES - 1) * step
    rows = client.klines(symbol, interval, first_open, last_open, limit=CANDLES)
    if [int(r[0]) for r in rows] != [first_open + i * step for i in range(CANDLES)]:
        raise DataError(f"{symbol}: some {interval} candles are missing")
    return {"symbol": symbol, "interval": interval,
            "columns": ["open_time_utc", "open", "high", "low", "close", "volume_million_usdt"],
            "candles": [[time.strftime("%Y-%m-%d %H:%M", time.gmtime(int(r[0]) / 1000)),
                         *(float(x) for x in r[1:5]), round(float(r[7]) / 1e6, 3)] for r in rows]}


def parse_opinions(text, symbols):
    """Reject the whole reply if it's incomplete or reviews the wrong coins."""
    try:
        rows = json.loads(text)["reviews"]
        if sorted(r["symbol"] for r in rows) != sorted(symbols):
            raise ReviewError("Gemini reviewed the wrong coins")
        if any(r["opinion"] not in OPINIONS or not isinstance(r["reason"], str) or not r["reason"].strip()
               for r in rows):
            raise ReviewError("Gemini gave an invalid opinion")
        return {r["symbol"]: {"opinion": r["opinion"], "reason": " ".join(r["reason"].split())[:400]} for r in rows}
    except (ValueError, KeyError, TypeError) as e:
        raise ReviewError("Gemini's opinion wasn't in the expected format") from e


def gemini_opinions(client, coins):
    """Ask Gemini about Python's coins, using closed candles. No balance or size is sent."""
    key = setting("GEMINI_API_KEY")
    if not key:
        raise ReviewError("Gemini isn't set up yet (see GUIDE.md)")
    sent = [{**{k: x[k] for k in ("symbol", "side", "entry", "stop", "target")},
             "has_signal": x["kind"] != "watch",
             "data": [closed_candles(client, x["symbol"], i) for i in ("4h", "1d")]} for x in coins]
    text = ask_gemini(PROMPT + json.dumps(sent, separators=(",", ":")), key,
                      setting("GEMINI_MODEL") or DEFAULT_MODEL, SCHEMA)
    return parse_opinions(text, [x["symbol"] for x in coins])


def run_and_save(result, gemini, equity, client=None):
    """Never raises an error. result is the Python scan, and gemini is Gemini's own scan."""
    timeframe = result.get("timeframe", C.DEFAULT_TIMEFRAME)
    out = {"for_scan": result["scanned_at"], "bar_close": result.get("bar_close"), "timeframe": timeframe,
           "python": {}, "gemini": {},
           "opinions": {}, "error": None, "opinion_error": None}
    coins = ([{**x, "kind": "setup"} for x in result["shortlist"]] + result.get("extras", []))[:C.SHORTLIST]
    client = client or Client(retries=2)
    try:
        with data_lock():  # this can update the saved funding history
            now, info = client.server_time(), client.symbols()
            for name, ideas in (("python", coins), ("gemini", gemini.get("picks") or [])):
                for x in ideas:
                    out[name][x["symbol"]] = check_idea(client, info, x, result["params"],
                                                        result["bar_close"], equity, now, timeframe)
    except Exception as e:
        out["error"] = str(e)[:200] if isinstance(e, DataError) else f"The checks failed ({type(e).__name__})"
    if coins and out["error"] is None:
        try:
            out["opinions"] = gemini_opinions(client, coins)
        except (ReviewError, DataError) as e:
            out["opinion_error"] = str(e)[:300]
        except Exception as e:
            out["opinion_error"] = f"Gemini's review failed ({type(e).__name__})"
    try:
        write_json(result_file(), out)
    except OSError as e:
        print(f"Couldn't save the cross-check ({type(e).__name__})", flush=True)
    return out


def show():
    from . import state  # imported here because state also imports this file
    python = state.scan_view() or {}
    print("\nCROSS-CHECK")
    for x in python.get("coins", []):
        v, opinion = x["verdict"], x.get("opinion")
        note = f" | Gemini's opinion: {opinion['opinion']}" if opinion else ""
        print(f"  #{x['rank']} {x['symbol']} {x['side']}: {v['summary']} - {v['result']}{note}")
    if python.get("opinion_error"):
        print("  Gemini's opinion:", python["opinion_error"].encode("ascii", "replace").decode())
