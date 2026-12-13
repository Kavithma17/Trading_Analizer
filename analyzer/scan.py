"""Live scan using the same rules as the backtest. It NEVER places orders.

python -m analyzer.scan [--timeframe 15m|1h|4h|1d]
"""
import argparse
import json
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

import numpy as np
import pandas as pd

from . import config as C
from . import protections as P
from . import simulate as M
from . import strategy as S
from .backtest import VERDICT, fingerprint
from .binance import BadRequest, BlockedError, Client, DataError
from .data import check_klines, update_funding, update_klines, write_json
from .lock import Busy, data_lock

LATEST = C.RESULTS / "latest_scan.json"
PROGRESS = C.RESULTS / "scan_progress.json"
LOADED_RULES = fingerprint()  # the rules this program is actually using


def save_progress(done, total, message):
    """Save progress for the dashboard. A problem here must never stop a scan."""
    try:
        write_json(PROGRESS, {"done": done, "total": total, "message": message})
    except OSError:
        pass


def age_limit_min(timeframe=C.DEFAULT_TIMEFRAME):
    """How old a signal can be. Never older than one candle, because a newer one has closed."""
    return min(C.LIVE_MAX_SIGNAL_AGE_MIN, C.TIMEFRAMES[timeframe] // 60_000)


def load_verdict(timeframe=C.DEFAULT_TIMEFRAME):
    """Return (approved, settings, reason). Any doubt means not approved.

    The backtest only tests the default timeframe, so no other timeframe is ever approved.
    """
    approved, params, reason = _load_verdict()
    if timeframe != C.DEFAULT_TIMEFRAME:
        return False, params, f"The backtest only tested {C.DEFAULT_TIMEFRAME} candles, not {timeframe}"
    return approved, params, reason


def _load_verdict():
    if not VERDICT.exists():
        return False, C.PARAM_GRID[0], "The backtest hasn't been run"
    v = json.loads(VERDICT.read_text(encoding="utf-8"))
    params = v.get("params") or C.PARAM_GRID[0]
    if fingerprint() != LOADED_RULES:
        return False, params, "The rules changed while this program was open, so restart it"
    if v.get("fingerprint") != fingerprint():
        return False, params, "The rules changed after the backtest, so it must be run again"
    return bool(v.get("approved")), params, v.get("reason", "")


def round_step(value, step, rounding):
    step = Decimal(str(step))
    return float((Decimal(str(value)) / step).to_integral_value(rounding=rounding) * step)


def past_results(events, now):
    """This coin's non-overlapping results that have closed (same method as the backtest)."""
    out, busy_until = [], -1
    for e in events.sort_values("entry_time").itertuples():
        if e.entry_time >= busy_until:
            busy_until = e.exit_time
            if e.exit_time <= now:
                out.append(e.r)
    return out


def trade_levels(info, entry, side, stop_dist, target_dist, equity):
    """Return (prices and size that fit Binance's rules, None), or (None, why they don't fit)."""
    rules = {x["filterType"]: x for x in info["filters"]}
    tick = rules["PRICE_FILTER"]["tickSize"]
    # Round the stop away from entry and size from that stop, so rounding can't add risk.
    # Round the target towards entry.
    rounding = ROUND_FLOOR if side > 0 else ROUND_CEILING
    stop = round_step(entry - side * stop_dist, tick, rounding)
    target = round_step(entry + side * target_dist, tick, rounding)
    if min(stop, target) <= 0:
        return None, "stop or target price isn't valid"
    qty = round_step(S.position(equity, entry, stop) / entry, rules["MARKET_LOT_SIZE"]["stepSize"], ROUND_FLOOR)
    if (qty < float(rules["MARKET_LOT_SIZE"]["minQty"]) or qty > float(rules["MARKET_LOT_SIZE"]["maxQty"])
            or qty * entry < float(rules["MIN_NOTIONAL"]["notional"])):
        return None, "position size is outside Binance's limits"
    return {"entry": entry, "stop": stop, "target": target, "qty": qty, "notional": round(qty * entry, 2),
            "planned_loss": round(qty * (abs(entry - stop) + entry * S.round_trip_cost()), 2)}, None


def score_parts(strength, hist_r, cost_r):
    """The points behind the ranking score. They add up to S.score (tested)."""
    return {"strength": 100 * C.W_STRENGTH * float(strength),
            "history": 100 * C.W_HISTORY * float(np.clip(hist_r + 0.5, 0, 1)),
            "cost": 100 * C.W_COST * (1 - float(np.clip(cost_r / 0.2, 0, 1)))}


def watch_level(f, params):
    """For a coin with no signal: (side, breakout price, distance in ATR), or None.

    For information only. A real signal still needs a candle close past this price and every other rule.
    """
    if params["kind"] != "breakout":
        return None
    x, recent = f.iloc[-1], f.iloc[-params["breakout"]:]
    atr_pct = x.atr / x.close
    if not (x.days >= C.MIN_HISTORY_DAYS and x.median_volume >= C.MIN_MEDIAN_VOLUME
            and C.MIN_ATR_PCT <= atr_pct <= C.MAX_ATR_PCT and params["stop_atr"] * atr_pct <= C.MAX_STOP_PCT
            and len(recent) == params["breakout"] and recent[["high", "low"]].notna().all().all()):
        return None
    if x.d_close > x.ema_slow and x.ema_fast > x.ema_slow and x.btc_trend == 1:
        side, level = 1, float(recent.high.max())
    elif x.d_close < x.ema_slow and x.ema_fast < x.ema_slow and x.btc_trend == -1:
        side, level = -1, float(recent.low.min())
    else:
        return None
    return side, level, float(side * (level - x.close) / x.atr)


def fill_list(client, top, setups, watch, symbols, params, equity):
    """Extra coins, so the page can show three. They're never used for trades.

    First: setups left out because they move like a higher-ranked coin ("similar").
    Then: coins closest to a breakout ("watch"). watch: [(distance, symbol, side, level, atr)].
    """
    need = C.SHORTLIST - len(top)
    used = {s["symbol"] for s in top}
    extras = [{**s, "kind": "similar"} for s in sorted(setups, key=lambda x: (-x["score"], x["symbol"]))
              if s["symbol"] not in used][:max(need, 0)]
    for _, sym, side, level, atr in sorted(watch)[:15]:
        if len(extras) >= need:
            break
        try:
            book = client.get("/fapi/v1/ticker/bookTicker", symbol=sym)
            bid, ask = float(book["bidPrice"]), float(book["askPrice"])
            if bid <= 0 or ask < bid:
                continue
            mid = (bid + ask) / 2
            spread = (ask - bid) / mid * 1e4
            stop_dist = params["stop_atr"] * atr
            levels, _ = trade_levels(symbols[sym], level, side, stop_dist, params["target_r"] * stop_dist, equity)
            if spread > C.LIVE_MAX_SPREAD_BPS or levels is None:
                continue
            extras.append({"symbol": sym, "kind": "watch", "side": "LONG" if side > 0 else "SHORT", "score": None,
                           **levels, "spread_bps": round(spread, 2), "distance_pct": side * (level - mid) / mid})
        except BlockedError:
            raise
        except DataError:
            continue  # an information-only coin must never stop the scan
    return extras


def make_setup(client, sym, info, f, fund, params, row, bar_close, equity, bar_ms=C.BAR_MS):
    """Return (setup, None), or (None, why this coin was removed)."""
    book = client.get("/fapi/v1/ticker/bookTicker", symbol=sym)
    bid, ask = float(book["bidPrice"]), float(book["askPrice"])
    if bid <= 0 or ask < bid:
        raise DataError(f"{sym}: invalid bid/ask")
    side = int(row.side)
    spread = (ask - bid) / ((ask + bid) / 2) * 1e4
    entry = ask if side > 0 else bid
    if spread > C.LIVE_MAX_SPREAD_BPS:
        return None, f"spread too wide ({spread:.1f} bps)"
    if abs(entry - row.close) > C.LIVE_MAX_DRIFT_ATR * row.atr:
        return None, "price has moved too far since the signal"

    levels, why = trade_levels(info, entry, side, row.stop_dist, row.target_dist, equity)
    if levels is None:
        return None, why

    past = past_results(M.build_events(sym, f, fund, params, bar_close, bar_ms=bar_ms), bar_close)
    hist_r = S.history_score(past)
    prem = client.get("/fapi/v1/premiumIndex", symbol=sym)
    try:  # for information only
        oi = float(client.get("/fapi/v1/openInterest", symbol=sym)["openInterest"]) * entry
    except BlockedError:
        raise
    except DataError:
        oi = None
    return {
        "symbol": sym, "side": "LONG" if side > 0 else "SHORT",
        "score": round(float(S.score(row.strength, hist_r, row.cost_r)), 1),
        "score_parts": score_parts(row.strength, hist_r, row.cost_r), **levels,
        "strength": round(float(row.strength), 3), "past_trades": len(past),
        "past_avg_r": round(float(np.mean(past)), 3) if past else None,
        "spread_bps": round(spread, 2), "funding_24h": float(row.funding_24h),
        "funding_rate": float(prem["lastFundingRate"]), "open_interest_usdt": oi,
        "exit_by": bar_close + C.MAX_HOLD_MS,
    }, None


def shortlist(setups, closes):
    """Top 3 by score, skipping a same-direction coin that moves almost the same way."""
    picked = []
    for s in sorted(setups, key=lambda x: (-x["score"], x["symbol"])):
        def same_bet(p):
            pair = pd.concat([closes[s["symbol"]], closes[p["symbol"]]], axis=1).pct_change(fill_method=None)
            return p["side"] == s["side"] and pair.iloc[:, 0].corr(pair.iloc[:, 1]) > C.MAX_CORRELATION
        if not any(same_bet(p) for p in picked):
            picked.append(s)
        if len(picked) == C.SHORTLIST:
            break
    return picked


def load_market(client, now, symbols, timeframe, bar_close):
    """BTC's daily features, for the BTC trend filter. Without them nothing can be checked."""
    bar_ms = C.TIMEFRAMES[timeframe]
    k = check_klines(update_klines(client, "BTCUSDT", now, symbols["BTCUSDT"]["onboardDate"], timeframe),
                     "BTCUSDT", bar_ms)
    k = k[k.index + bar_ms <= bar_close]
    if k.empty or int(k.index[-1]) + bar_ms != bar_close:
        raise DataError("BTCUSDT: the latest closed candle is missing")
    return S.daily_features(S.to_grid(S.trim_dead(k), bar_ms), bar_ms)


def run_scan(client, equity=C.START_EQUITY, history=(), timeframe=C.DEFAULT_TIMEFRAME):
    """history: closed paper trades, used for the loss protections."""
    bar_ms = C.TIMEFRAMES[timeframe]
    approved, params, reason = load_verdict(timeframe)
    paused, cooldown = P.pause_until(history), P.cooldowns(history)
    now = client.server_time()
    bar_close = now // bar_ms * bar_ms
    symbols = {s: i for s, i in client.symbols().items() if i["status"] == "TRADING"}
    volume = {t["symbol"]: float(t["quoteVolume"]) for t in client.get("/fapi/v1/ticker/24hr")}
    candidates = [s for s in symbols if volume.get(s, 0) >= C.LIVE_MIN_24H_VOLUME
                  and now - symbols[s]["onboardDate"] >= C.MIN_HISTORY_DAYS * C.DAY_MS]
    if "BTCUSDT" not in candidates:
        raise DataError("BTCUSDT is missing from Binance's data")
    market = load_market(client, now, symbols, timeframe, bar_close)

    setups, watch, closes, errors, removed = [], [], {}, {}, {}
    no_funding = pd.Series([0.0], index=[0])
    for n, sym in enumerate(candidates):
        if n % 5 == 0:
            save_progress(n, len(candidates), f"Checking coins: {n} of {len(candidates)}")
        try:
            k = check_klines(update_klines(client, sym, now, symbols[sym]["onboardDate"], timeframe), sym, bar_ms)
            if k.empty or int(k.index[-1]) + bar_ms != bar_close:
                raise DataError("the latest closed candle is missing")
            grid = S.to_grid(S.trim_dead(k), bar_ms)
            # First pass without funding, so we only download funding for coins that need it.
            f = S.features(grid, no_funding, bar_ms, market)
            f["funding_24h"] = 0.0
            first = S.signals(f, params)
            if first.empty or int(first.index[-1]) + bar_ms != bar_close:
                near = watch_level(f, params)
                if near and cooldown.get(sym, 0) <= bar_close:
                    watch.append((near[2], sym, near[0], near[1], float(f.atr.iloc[-1])))
                continue
            if cooldown.get(sym, 0) > bar_close:
                removed[sym] = "traded recently (1-day wait)"
                continue
            fund = update_funding(client, sym, now, symbols[sym]["onboardDate"])
            if fund.empty or now - int(fund.index[-1]) > 9 * 3_600_000:
                raise DataError("funding data is out of date")
            f = S.features(grid, fund, bar_ms, market)
            sig = S.signals(f, params)
            if sig.empty or int(sig.index[-1]) + bar_ms != bar_close:
                removed[sym] = "funding cost too high"
                continue
            setup, why = make_setup(client, sym, symbols[sym], f, fund, params, sig.iloc[-1], bar_close, equity,
                                    bar_ms)
            if setup is None:
                removed[sym] = why
            else:
                setups.append(setup)
                closes[sym] = grid.close.iloc[-180:]
        except BlockedError:
            raise
        except (BadRequest, DataError) as e:
            errors[sym] = str(e)
    if "BTCUSDT" in errors or len(errors) > 0.05 * len(candidates):
        raise DataError(f"{len(errors)} of {len(candidates)} coins have data errors: {dict(list(errors.items())[:3])}")

    top = shortlist(setups, closes)
    extras = fill_list(client, top, setups, watch, symbols, params, equity)
    # Check the time again: slow downloads can make a signal too old.
    finished = client.server_time()
    age_min = (finished - bar_close) / 60_000
    max_age = age_limit_min(timeframe)
    if not top:
        status, message = "NO TRADE", "No coin passed every rule"
    elif not approved:
        status, message = "NO TRADE", f"Strategy not approved: {reason}. Setups below are UNPROVEN, for research only"
    elif paused > bar_close:
        until = pd.Timestamp(paused, unit="ms").strftime("%Y-%m-%d %H:%M UTC")
        status, message = "NO TRADE", f"New trades are paused after recent losses until {until}"
    elif age_min > max_age:
        status, message = "NO TRADE", f"Signals are {age_min:.0f} min old (limit {max_age}). Wait for the next {timeframe} candle"
    else:
        status, message = top[0]["side"], f"Best setup: {top[0]['symbol']} (paper trading only)"
    return {"status": status, "message": message, "approved": approved, "params": params, "timeframe": timeframe,
            "paused_until": paused,
            "bar_close": bar_close, "scanned_at": finished, "signal_age_min": round(age_min, 1),
            "fresh": age_min <= max_age, "coins_checked": len(candidates),
            "equity": equity, "shortlist": top, "best": top[0] if top else None, "extras": extras,
            "removed": removed, "errors": errors}


def history_file():
    return C.RESULTS / "signal_history.jsonl"


def save_history(result):
    """Save every setup found by this scan. Watch-only coins aren't signals, so they aren't saved.

    A problem here must never stop a scan.
    """
    approved = result["status"] in ("LONG", "SHORT")
    found = [(x, approved) for x in result["shortlist"]]
    found += [(x, False) for x in result.get("extras", []) if x["kind"] == "similar"]
    keep = ("symbol", "side", "entry", "stop", "target", "qty", "planned_loss", "score")
    rows = [{**{k: x.get(k) for k in keep}, "bar_close": result["bar_close"],
             "timeframe": result.get("timeframe", C.DEFAULT_TIMEFRAME),
             "scanned_at": result["scanned_at"], "approved": ok} for x, ok in found]
    if rows:
        try:
            with open(history_file(), "a", encoding="utf-8") as fh:
                fh.write("".join(json.dumps(r) + "\n" for r in rows))
        except OSError as e:
            print(f"Couldn't save the signal history ({type(e).__name__})", flush=True)


def scan_and_save(client=None, equity=C.START_EQUITY, history=(), timeframe=C.DEFAULT_TIMEFRAME):
    """Raises Busy, without changing the saved result, if another scan or update is running."""
    with data_lock():
        try:
            result = run_scan(client or Client(), equity, history, timeframe)
        except Exception as e:  # any failure must replace the old signal
            result = {"status": "DATA ERROR", "message": f"{type(e).__name__}: {e}", "approved": False,
                      "timeframe": timeframe,
                      "fresh": False, "shortlist": [], "best": None,
                      "scanned_at": int(pd.Timestamp.now(tz="UTC").timestamp() * 1000)}
        write_json(LATEST, result)
        save_history(result)
    return result


def main():
    from . import crosscheck, gemini_scan
    from .paper import load
    from .review import review_and_save, show
    ap = argparse.ArgumentParser()
    ap.add_argument("--timeframe", choices=list(C.TIMEFRAMES), default=C.DEFAULT_TIMEFRAME,
                    help=f"candle timeframe to scan (only {C.DEFAULT_TIMEFRAME} is backtested)")
    timeframe = ap.parse_args().timeframe
    account = load()
    try:
        r = scan_and_save(equity=account["equity"], history=account["closed"], timeframe=timeframe)
    except Busy as e:
        raise SystemExit(str(e))
    print(f"\n{r['status']}: {r['message']}")
    if r["status"] == "DATA ERROR":
        raise SystemExit(1)
    print(f"Timeframe: {r['timeframe']} | strategy: {r['params']}\nCoins checked: {r['coins_checked']} | signal age: {r['signal_age_min']} min | "
          f"removed by live checks: {r['removed']} | data errors: {r['errors']}")
    for n, s in enumerate(r["shortlist"], 1):
        label = "" if r["status"] in ("LONG", "SHORT") else "  [RESEARCH ONLY]"
        print(f"{n}. {s['symbol']} {s['side']}  score {s['score']}/100 (not a win chance){label}\n"
              f"   entry {s['entry']}  stop {s['stop']}  target {s['target']}  size {s['notional']} USDT  "
              f"planned loss {s['planned_loss']} USDT\n"
              f"   past trades {s['past_trades']}, average {s['past_avg_r']} R  spread {s['spread_bps']} bps")
    if r["shortlist"]:
        save_progress(1, 1, "Checking the news with Gemini (up to about 4 minutes if it's slow)...")
        show(review_and_save(r))
    # This runs last and never gets r["shortlist"], so it can't affect or copy Python's picks.
    ideas = gemini_scan.run_and_save(
        r["scanned_at"], account["equity"],
        progress=lambda n: save_progress(1, 1, f"Gemini is making its own picks (step {n})..."))
    gemini_scan.show(ideas)
    # Both lists are final now, so checking them can't change either one.
    save_progress(1, 1, "Cross-checking Python's and Gemini's coins...")
    crosscheck.run_and_save(r, ideas, account["equity"])
    crosscheck.show()


if __name__ == "__main__":
    main()
