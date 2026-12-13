"""Runs the dashboard's page code on different results. Skipped if Node.js isn't installed."""
import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js isn't installed")
NOW = int(time.time() * 1000)
CHECKS = [{"name": "Rule A", "ok": True}, {"name": "Rule B", "ok": False}]
VERDICT = {"recommended": False, "result": "NOT RECOMMENDED", "passed": 1, "total": 2,
           "summary": "1 of 2 checks passed", "checks": CHECKS, "why": "Failed: Rule B"}
NOT_CHECKED = {**VERDICT, "passed": None, "total": None, "checks": [], "why": "Couldn't check it: offline"}
LEVELS = {"side": "SHORT", "entry": 100.0, "stop": 105.0, "target": 90.0, "notional": 900.0,
          "planned_loss": 50.0, "target_profit": 90.0}


def news(verdict):
    none = verdict == "NO NEWS"
    return {"verdict": verdict, "news_rating": None if none else 20, "reason": f"news reason {verdict}",
            "headlines": [] if none else [
                {"title": "Headline", "link": "javascript:bad", "source": "S", "time": NOW}]}


def coin(rank, symbol, kind="setup", **changes):
    return {**LEVELS, "rank": rank, "symbol": symbol, "kind": kind, "label": "Research only, not a trade",
            "score": 60.0, "score_parts": {"strength": 30, "history": 15, "cost": 15}, "tradeable": False,
            "backtest_average": -0.32, "verdict": VERDICT, "opinion": {"opinion": "UNSURE", "reason": "Mixed."},
            "news": news("NO NEWS"), "number_problems": [], "past_trades": 0, "past_avg_r": None,
            "spread_bps": 1.0, "funding_rate": 0.0001, "open_interest_usdt": None, "exit_by": NOW, **changes}


def watch(rank, symbol, distance=0.01):
    c = coin(rank, symbol, "watch", score=None, distance_pct=distance, news=None, number_problems=None,
             opinion=None, verdict=NOT_CHECKED)
    for key in ("score_parts", "past_trades", "past_avg_r", "funding_rate", "open_interest_usdt", "exit_by"):
        del c[key]  # the scanner doesn't save these for watch-only coins
    return c


def page_state(**changes):
    metrics = {"trades": 2, "avg_r": -0.1, "win_rate": 0.5, "profit_factor": 0.9, "return": -0.01, "max_drawdown": 0.02}
    pick = {**LEVELS, "rank": 1, "symbol": "GEMUSDT", "opinion_score": 50, "reason": "Gemini reason",
            "intervals": ["1d", "4h"], "verdict": VERDICT}
    return {
        "approved": False, "reason": "Walk-forward test failed; the holdout data was not used", "running": False,
        "busy": False, "progress": {"fraction": 0, "message": ""}, "failure": None, "next_close": NOW + 4_000_000,
        "too_old": True, "timeframes": ["15m", "1h", "4h", "1d"], "default_timeframe": "4h", "scan_timeframe": None,
        "timing": {tf: {"next_close": NOW + 600_000, "too_old": False} for tf in ("15m", "1h", "4h", "1d")},
        "scan": {"status": "NO TRADE", "message": "m", "usable": False, "scanned_at": NOW, "coins_checked": 98,
                 "timeframe": "4h", "approved": False,
                 "params": {"kind": "breakout"}, "reviewed": True, "review_error": None, "opinion_error": None,
                 "coins": [coin(1, "AAAUSDT"), watch(2, "BBBUSDT"), watch(3, "CCCUSDT", -0.01)],
                 "removed": {"DDDUSDT": "price moved"}, "errors": {"EEEUSDT": "offline"}},
        "gemini": {"scanned_at": NOW, "model": "m", "error": None, "coins_checked": ["GEMUSDT"], "data_calls": 2,
                   "expired": True, "picks": [pick]},
        "history": [{**LEVELS, "symbol": "OLDUSDT", "score": None, "bar_close": NOW, "timeframe": "4h", "first_seen": NOW,
                     "last_seen": NOW, "times_seen": 1, "in_latest": False, "approved": False, "approximate": True}],
        "backtest": {"walk_forward": metrics, "stress": metrics, "holdout": None,
                     "by_side": {"long": metrics, "short": metrics}, "by_strategy": {"breakout": metrics},
                     "folds": [{"start": "2023-01-01", "param": 1, "strategy": "breakout", "trades": 2, "sum_r": -1.0},
                               {"start": "2023-04-01", "param": None, "strategy": "none", "trades": 0, "sum_r": 0.0}],
                     "checks": {"Profit": False, "Trades": True},
                     "btc_buy_and_hold": {"return": 1.0, "max_drawdown": 0.5}, "equity": [[1, 0.0], [NOW, -0.01]]},
        **changes}


def run_page(states):
    r = subprocess.run([NODE, str(Path(__file__).with_name("page_check.js"))], input=json.dumps(states),
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_every_kind_of_result_loads_without_errors():
    base = page_state()["scan"]
    good = {**VERDICT, "recommended": True, "passed": 1, "total": 1, "checks": [{"name": "Rule A", "ok": True}]}
    out = run_page({
        "normal": page_state(),
        "no_gemini": page_state(gemini=None),
        "gemini_error": page_state(gemini={**page_state()["gemini"], "error": "busy", "picks": []}),
        "warnings": page_state(scan={**base, "opinion_error": "busy", "coins": [
            coin(1, "AAAUSDT", news=news("AVOID"), number_problems=["wrong stop"]),
            coin(2, "BBBUSDT", "similar", news=None)]}),
        "no_coins": page_state(scan={**base, "coins": []}, gemini=None),
        "data_error": page_state(gemini=None, scan={
            **base, "status": "DATA ERROR", "message": "offline", "params": None, "coins_checked": None,
            "coins": [], "removed": {}, "errors": {}}),
        "running": page_state(running=True, scan=None, gemini=None, progress={
            "fraction": 1, "message": "Gemini is making its own picks (step 2)..."}),
        "failed": page_state(failure="Traceback", scan=None, gemini=None),
        "empty": page_state(scan=None, gemini=None, history=[], backtest=None),
        "approved": page_state(approved=True, scan={
            **base, "status": "LONG", "message": "Best setup", "usable": True,
            "coins": [coin(1, "AAAUSDT", tradeable=True, verdict=good)]}),
    })
    for name, page in out.items():
        assert not page["errors"] and not page["offline"], (name, page["errors"])
        shown = json.dumps(page["text"])
        assert "undefined" not in shown and "[object" not in shown and "NaN" not in shown, name

    normal = out["normal"]["text"]
    assert out["normal"]["tone"] == "neutral" and "No trade right now" not in json.dumps(normal)
    for text in ("4 coins checked", "Old ideas", "Waiting for a 4h close below 100 (1.0% away)",
                 "Price is past 100", "Checks: not available", "Checks: 1 of 2 passed", "Gemini is unsure"):
        assert text in normal["results"], text
    for text in ("Research only", "research only", "Untested", "Not recommended", "paper trading only"):
        assert text not in json.dumps(normal), text
    for text in ("Strategy's backtest average", "Estimated loss or profit", "No news check"):
        assert text not in normal["results"], text
    assert "OLD USDT" in normal["history"] and "not trades to take now" not in normal["history"]
    assert "Last scan" in normal["facts"] and "Recommended" not in normal["facts"] and "Strategy" not in normal["facts"]

    warnings = out["warnings"]["text"]["results"]
    assert warnings.count("news reason AVOID") == 1 and "wrong stop" in warnings
    assert out["data_error"]["tone"] == "bad" and "offline" in out["data_error"]["text"]["results"]
    assert "recommended" not in out["data_error"]["text"]["results"].lower()
    assert out["running"]["tone"] == "busy" and "AAA" not in out["running"]["text"]["results"]
    assert "Don't use any older signal" in out["failed"]["text"]["results"]
    assert out["approved"]["tone"] == "good"
    assert "✓ Recommended" in out["approved"]["text"]["results"]


def test_page_errors_are_not_shown_as_connection_errors():
    broken = page_state()
    del broken["scan"]["coins"]
    page = run_page({"x": broken})["x"]
    assert page["tone"] == "bad" and page["offline"] and page["errors"]
    assert page["text"]["results"] == ""
