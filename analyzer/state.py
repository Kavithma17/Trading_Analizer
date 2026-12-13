"""What's safe to show right now. The dashboard and Telegram both use THIS code."""
import json
import time

import pandas as pd

from . import config as C
from . import crosscheck, gemini_scan, paper, review, scan
from . import simulate as M
from . import strategy as S
from .backtest import VERDICT

TRADES_CSV = "walk_forward_trades.csv"


def read(path):
    for _ in range(5):  # the file may be in the middle of being replaced
        try:
            return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        except (PermissionError, FileNotFoundError):
            time.sleep(0.1)
    return None


def timing(now_ms=None, timeframe=C.DEFAULT_TIMEFRAME):
    """When the next candle closes, and whether signals from the last one are too old."""
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    bar_ms = C.TIMEFRAMES[timeframe]
    bar = int(now_ms // bar_ms * bar_ms)
    return {"next_close": bar + bar_ms, "too_old": now_ms - bar > scan.age_limit_min(timeframe) * 60_000}


def coin_label(kind, rank, usable):
    if kind == "watch":
        return "Watch only: no signal yet"
    if kind == "similar":
        return "Research only: moves closely with a higher-ranked coin"
    if not usable:
        return "Research only, not a trade"
    return "Best setup (paper trading only)" if rank == 1 else "Setup (paper trading only)"


def money(x, avg_r):
    """Profit and loss in USDT, after estimated fees and slippage but before funding."""
    costs = x["qty"] * x["entry"] * S.round_trip_cost()
    return {"target_profit": round(x["qty"] * abs(x["target"] - x["entry"]) - costs, 2),
            # The whole strategy's average in the walk-forward test, NOT a forecast for this coin.
            "backtest_average": None if avg_r is None else round(avg_r * x["planned_loss"], 2)}


def cross_data(scanned_at):
    c = read(crosscheck.result_file())
    return c if c and c.get("for_scan") == scanned_at else None  # otherwise it's for an older scan


def idea_verdict(cross, source, x, tradeable, approved, now_ms):
    """Final result for one idea. Signal age and approval are checked again NOW.

    RECOMMENDED needs every check to pass AND a current Python paper-trade signal.
    Gemini's opinion isn't used.
    """
    row = cross[source].get(x["symbol"]) if cross else None
    if not row or row.get("error") or row.get("side") != x["side"] or not row.get("checks"):
        why = (row or {}).get("error") or (cross or {}).get("error") or "this coin hasn't been cross-checked"
        return {"recommended": False, "result": "NOT RECOMMENDED", "passed": None, "total": None,
                "summary": "Not checked", "checks": [], "why": f"Couldn't check it: {why}"}
    age_min = (now_ms - cross["bar_close"]) / 60_000
    timeframe = cross.get("timeframe", C.DEFAULT_TIMEFRAME)
    limit = scan.age_limit_min(timeframe)
    checks = [*row["checks"],
              {"name": f"Scan's {timeframe} candle closed within the last {limit} minutes",
               "ok": 0 <= age_min <= limit},
              {"name": "Strategy passed its backtest", "ok": bool(approved)}]
    failed = [c["name"] for c in checks if not c["ok"]]
    good = not failed and bool(tradeable)
    if failed:
        why = "Failed: " + "; ".join(failed)
    elif not good:
        why = "It passed every check, but isn't one of Python's current paper-trade signals"
    else:
        why = "It passed every check. This is for paper trading only and doesn't guarantee profit"
    passed = len(checks) - len(failed)
    return {"recommended": good, "result": "RECOMMENDED (paper trading only)" if good else "NOT RECOMMENDED",
            "passed": passed, "total": len(checks), "summary": f"{passed} of {len(checks)} checks passed",
            "checks": checks, "why": why}


def scan_view(now_ms=None):
    """The latest scan, checked again NOW. Saved signals expire, and approval can be lost."""
    s = read(scan.LATEST)
    if s is None:
        return None
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    timeframe = s.get("timeframe", C.DEFAULT_TIMEFRAME)
    approved = scan.load_verdict(timeframe)[0]
    status, message, usable = s["status"], s["message"], False
    if status in ("LONG", "SHORT"):
        age_min = (now_ms - s["bar_close"]) / 60_000
        usable = bool(approved and s["approved"] and s["fresh"] and 0 <= age_min <= scan.age_limit_min(timeframe))
        if not usable:
            status, message = "NO TRADE", "This signal has expired or is no longer approved"
    elif status != "DATA ERROR":
        status = "NO TRADE"

    rev = read(review.REVIEW)
    if rev and rev.get("scanned_at") != s["scanned_at"]:
        rev = None  # this review is for an older scan
    avg_r = ((read(VERDICT) or {}).get("walk_forward") or {}).get("avg_r")
    cross = cross_data(s["scanned_at"])
    coins = []
    listed = [{**x, "kind": "setup"} for x in s.get("shortlist", [])] + s.get("extras", [])
    for rank, x in enumerate(listed[:C.SHORTLIST], 1):
        news = rev["reviews"].get(x["symbol"]) if rev else None
        if news:
            news = {**news, "headlines": [rev["headlines"][str(i)] for i in news["headline_ids"]]}
        tradeable = usable and x["kind"] == "setup"
        coins.append({**x, **money(x, avg_r), "rank": rank, "news": news,
                      "label": coin_label(x["kind"], rank, usable), "tradeable": tradeable,
                      "verdict": idea_verdict(cross, "python", x, tradeable, approved, now_ms),
                      "opinion": cross["opinions"].get(x["symbol"]) if cross else None,
                      "number_problems": rev["number_problems"].get(x["symbol"]) if rev else None})
    return {"status": status, "message": message, "usable": usable, "scanned_at": s["scanned_at"],
            "timeframe": timeframe, "approved": approved,
            "coins_checked": s.get("coins_checked"), "params": s.get("params"), "coins": coins,
            "opinion_error": cross.get("opinion_error") if cross else None,
            "reviewed": rev is not None, "review_error": rev.get("gemini_error") if rev else None,
            "removed": s.get("removed") or {}, "errors": s.get("errors") or {}}


def equity_curve(trades_expected):
    """Fake-balance change after each walk-forward trade, as [time, fraction]."""
    path = C.RESULTS / TRADES_CSV
    if not path.exists():
        return []
    t = pd.read_csv(path)
    if len(t) != trades_expected:
        return []  # this file is from a different backtest
    equity = (1 + pd.Series(M.account_returns(t))).cumprod() - 1
    start = int(t.entry_time.iloc[0])
    return [[start, 0.0]] + [[int(a), round(float(b), 6)] for a, b in zip(t.exit_time, equity)]


def backtest_view():
    v = read(VERDICT)
    if not v or "walk_forward" not in v:
        return None
    keep = ("walk_forward", "stress", "holdout", "by_side", "by_strategy", "folds", "checks",
            "btc_buy_and_hold", "coins", "coins_settling")
    return {**{k: v.get(k) for k in keep}, "equity": equity_curve(v["walk_forward"]["trades"])}


def paper_view():
    out = []
    for research, title in ((False, "Approved strategy"), (True, "Research only (unproven)")):
        p = read(paper.path(research))
        if p is None:
            out.append({"title": title, "started": False})
            continue
        r = [t["r"] for t in p["closed"]]
        out.append({"title": title, "started": True, "equity": p["equity"],
                    "change": p["equity"] / C.START_EQUITY - 1, "open": p["open"], "closed_count": len(r),
                    "avg_r": sum(r) / len(r) if r else None,
                    "win_rate": sum(x > 0 for x in r) / len(r) if r else None,
                    "closed": p["closed"][-50:][::-1], "ratings": review.stats(research)})
    return out


def gemini_view(now_ms=None):
    """Gemini's own ideas for the latest Python scan. They're never tradeable."""
    g, latest = read(gemini_scan.result_file()), read(scan.LATEST)
    if not g or not latest or g.get("for_scan") != latest.get("scanned_at"):
        return None  # these ideas are for an older scan
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    age_min = (now_ms - g["scanned_at"]) / 60_000
    expired = not 0 <= age_min <= C.LIVE_MAX_SIGNAL_AGE_MIN
    cross = cross_data(latest["scanned_at"])
    approved = scan.load_verdict(latest.get("timeframe", C.DEFAULT_TIMEFRAME))[0]
    # Gemini's idea needs Python to have a current signal for the same coin and direction.
    python = (scan_view(now_ms) or {"coins": []}) if g["picks"] else {"coins": []}
    signals = {(c["symbol"], c["side"]) for c in python["coins"] if c["tradeable"]}
    return {"scanned_at": g["scanned_at"], "model": g["model"], "error": g["error"],
            "coins_checked": g["coins_checked"], "data_calls": g["data_calls"],
            "expired": expired,
            "picks": [{**p, "rank": n, "target_profit": money(p, None)["target_profit"],
                       "verdict": idea_verdict(cross, "gemini", p, not expired and (p["symbol"], p["side"]) in signals,
                                               approved, now_ms)}
                      for n, p in enumerate(g["picks"], 1)]}


def history_view(limit=100):
    """Past signals, newest first: one row for each coin, direction, timeframe and candle.

    The prices are from when the signal was first seen. These are records, never current signals.
    """
    path = scan.history_file()
    if not path.exists():
        return []
    groups = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            r = json.loads(line)
            tf = r.get("timeframe", C.DEFAULT_TIMEFRAME)  # older records were all 4h
            groups.setdefault((r["symbol"], r["side"], tf, r["bar_close"]), []).append((r["scanned_at"], r))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue  # skip a damaged line, such as one cut off by a crash
    latest = (read(scan.LATEST) or {}).get("scanned_at")
    out = []
    for seen in groups.values():
        seen.sort(key=lambda x: x[0])
        first = next((r for _, r in seen if r.get("entry") is not None), None)
        if first is None:
            continue
        out.append({**{k: first[k] for k in ("symbol", "side", "entry", "stop", "target", "planned_loss", "score",
                                             "bar_close")},
                    "timeframe": first.get("timeframe", C.DEFAULT_TIMEFRAME),
                    "target_profit": money(first, None)["target_profit"],
                    "first_seen": seen[0][0], "last_seen": seen[-1][0], "times_seen": len({t for t, _ in seen}),
                    "in_latest": seen[-1][0] == latest,
                    "approved": any(r.get("approved") for _, r in seen),
                    "approximate": any(r.get("restored") for _, r in seen)})
    return sorted(out, key=lambda x: (-x["first_seen"], x["symbol"]))[:limit]


def full_state(job, busy):
    approved, _, reason = scan.load_verdict()
    running, failure = job.running(), job.failure()
    fraction, message = job.progress() if running else (0.0, "")
    # Don't show an older result during a scan, or after a scan that didn't finish.
    return {"approved": approved, "reason": reason, "running": running, "busy": busy,
            "progress": {"fraction": fraction, "message": message}, "failure": failure, **timing(),
            "timeframes": list(C.TIMEFRAMES), "default_timeframe": C.DEFAULT_TIMEFRAME,
            "timing": {tf: timing(timeframe=tf) for tf in C.TIMEFRAMES},
            "scan_timeframe": getattr(job, "timeframe", None) if running else None,
            "scan": None if running or failure else scan_view(),
            "gemini": None if running or failure else gemini_view(),
            "backtest": backtest_view(), "history": history_view()}
