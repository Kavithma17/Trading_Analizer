"""Paper trading with fake money. It never connects to a Binance account.

python -m analyzer.paper              Trade only if the strategy passed every check
python -m analyzer.paper --research   Also track UNPROVEN setups, in a separate account
Keep it running. If it stops, it uses 1-minute candles to catch up when it restarts.
"""
import argparse
import json
import time

from . import config as C
from . import protections as P
from . import strategy as S
from .binance import BlockedError, Client, DataError
from .data import write_json
from .lock import Busy

MINUTE = 60_000


def path(research=False):
    return C.RESULTS / ("paper_research.json" if research else "paper_approved.json")


def load(research=False):
    p = path(research)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"equity": C.START_EQUITY, "open": None, "closed": [], "last_bar": 0}


def find_exit(trade, candles):
    """candles: [open time, open, high, low, close] for each CLOSED minute, oldest first.

    With a trailing stop (trail_dist), the stop moves only when a 4h candle closes, to
    trail_dist from the best price so far, like in the backtest. The moved stop and best
    price are saved in the trade, so a restart carries on from them.
    """
    side = 1 if trade["side"] == "LONG" else -1
    stop, target, trail = trade["stop"], trade["target"], trade.get("trail_dist")
    best = trade.get("best", trade["entry"])

    def stopped(price, reason):
        return "trail" if side * (price - trade["entry"]) > 0 else reason
    for t, o, h, l, _ in candles:
        if trail and t % C.BAR_MS == 0 and t > trade["entry_time"]:
            stop = max(stop, best - trail) if side > 0 else min(stop, best + trail)
            trade["stop"] = stop
        if side * (o - stop) <= 0:
            return o, t, stopped(o, "stop_gap")
        if t >= trade["exit_by"]:
            return o, t, "time"
        if (l <= stop) if side > 0 else (h >= stop):
            return stop, t + MINUTE, stopped(stop, "stop")
        if (h >= target) if side > 0 else (l <= target):
            return target, t + MINUTE, "target"
        if trail:
            best = trade["best"] = max(best, h) if side > 0 else min(best, l)
    return None


def funding_paid(client, trade, end):
    """Total funding rate this side paid, counted the same way as in the backtest."""
    total, start = 0.0, trade["entry_time"]
    while start <= end:
        page = client.funding(trade["symbol"], start)
        total += sum(float(x["fundingRate"]) for x in page if int(x["fundingTime"]) <= end)
        if len(page) < 1000:
            break
        start = int(page[-1]["fundingTime"]) + 1
    return max((1 if trade["side"] == "LONG" else -1) * total, 0.0)


def update_open(client, state, save):
    """Check every closed minute since the last check, and close the trade if needed."""
    trade = state["open"]
    while trade:
        now = client.server_time()
        start = trade["checked_to"]
        if start + MINUTE > now:
            return
        rows = [r for r in client.klines(trade["symbol"], "1m", start) if int(r[0]) + MINUTE <= now]
        if not rows:
            if now - start > 5 * MINUTE:
                raise DataError(f"{trade['symbol']}: 1-minute candles are missing")
            return
        candles = [[int(r[0])] + [float(x) for x in r[1:5]] for r in rows]
        if any(c[0] != start + i * MINUTE for i, c in enumerate(candles)):
            raise DataError(f"{trade['symbol']}: gap in 1-minute candles")
        found = find_exit(trade, candles)
        if not found:
            trade["checked_to"] = candles[-1][0] + MINUTE
            save()
            continue
        price, when, why = found
        side = 1 if trade["side"] == "LONG" else -1
        costs = trade["notional"] * (S.round_trip_cost() + funding_paid(client, trade, when))
        pnl = side * (price - trade["entry"]) * trade["qty"] - costs
        state["closed"].append({**trade, "exit": price, "exit_time": when, "reason": why,
                                "account_return": pnl / state["equity"],
                                "pnl": round(pnl, 2), "r": round(pnl / trade["planned_loss"], 3)})
        state["equity"] = round(state["equity"] + pnl, 2)
        state["open"] = trade = None
        save()


def maybe_open(state, scan, research=False):
    """Open the best trade if it's fresh and allowed. Returns True if one was opened."""
    best = scan.get("best")
    if state["open"] or not best or not scan["fresh"] or scan["status"] == "DATA ERROR":
        return False
    if not research and not scan["approved"]:
        return False
    if scan["bar_close"] <= state["last_bar"]:
        return False
    # Check again here, because a trade may have closed while the scan was running.
    closed, bar = state["closed"], scan["bar_close"]
    if P.pause_until(closed) > bar or P.cooldowns(closed).get(best["symbol"], 0) > bar:
        return False
    entry_time = scan["scanned_at"]
    # Start with the next full minute: this minute includes prices from before entry.
    trail = abs(best["entry"] - best["stop"]) if (scan.get("params") or {}).get("trail") else None
    state["open"] = {**best, "entry_time": entry_time, "checked_to": (entry_time // MINUTE + 1) * MINUTE,
                     "proven": bool(scan["approved"]), "trail_dist": trail, "first_stop": best["stop"]}
    state["last_bar"] = scan["bar_close"]
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--research", action="store_true", help="also track unproven setups in a separate account")
    research = ap.parse_args().research
    from .review import review_and_save
    from .scan import scan_and_save

    client, state, scanned_bar = Client(), load(research), 0
    def save():
        write_json(path(research), state)
    save()
    print(f"Paper trading ({'RESEARCH' if research else 'approved only'}), "
          f"equity {state['equity']} USDT. Press Ctrl+C to stop.", flush=True)
    while True:
        try:
            update_open(client, state, save)
            now = client.server_time()
            bar = now // C.BAR_MS * C.BAR_MS
            if bar > scanned_bar and now - bar >= 15_000:  # give Binance time to finish the candle
                result = scan_and_save(client, state["equity"], state["closed"])
                print(f"{time.strftime('%Y-%m-%d %H:%M')} {result['status']}: {result['message']}", flush=True)
                if result["status"] != "DATA ERROR":
                    scanned_bar = bar
                    update_open(client, state, save)  # check again after the slow scan
                    if maybe_open(state, result, research):
                        save()
                        print(f"  Opened paper trade: {state['open']['side']} {state['open']['symbol']}", flush=True)
                    # Review AFTER the trade decision, so Gemini can't change or delay it.
                    if result["shortlist"]:
                        review_and_save(result)
        except BlockedError as e:
            raise SystemExit(f"Stopped: {e}")
        except Busy as e:
            print("Waiting:", e, flush=True)
        except DataError as e:
            print("DATA ERROR, will retry:", e, flush=True)
        time.sleep(60)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Stopped. Your paper trades are saved.")
