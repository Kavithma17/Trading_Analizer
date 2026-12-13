"""Tests for the live scanner's safety checks and for paper trading."""
import json
from decimal import ROUND_CEILING, ROUND_FLOOR

import numpy as np
import pandas as pd
import pytest

from analyzer import config as C
from analyzer import paper, scan
from analyzer import simulate as M
from analyzer.binance import DataError

TRADE = {"symbol": "X", "side": "LONG", "entry": 100.0, "stop": 95.0, "target": 110.0, "qty": 10.0,
         "notional": 1000.0, "planned_loss": 52.0, "exit_by": 10**12, "entry_time": 0, "checked_to": 0}


def test_verdict_fails_safely(tmp_path, monkeypatch):
    v = tmp_path / "verdict.json"
    monkeypatch.setattr(scan, "VERDICT", v)
    assert scan.load_verdict()[0] is False
    v.write_text(json.dumps({"approved": True, "fingerprint": "old", "params": None}))
    assert scan.load_verdict()[0] is False
    v.write_text(json.dumps({"approved": True, "fingerprint": scan.fingerprint(), "params": C.PARAM_GRID[1]}))
    assert scan.load_verdict()[:2] == (True, C.PARAM_GRID[1])
    monkeypatch.setattr(scan, "LOADED_RULES", "older rules")  # the rules changed after this program opened
    assert scan.load_verdict()[0] is False


def test_any_error_replaces_the_old_signal(tmp_path, monkeypatch):
    monkeypatch.setattr(scan, "LATEST", tmp_path / "latest.json")
    monkeypatch.setattr(C, "DATA", tmp_path)
    scan.LATEST.write_text('{"status": "LONG"}')

    class Broken:
        def server_time(self):
            raise DataError("offline")
    scan.scan_and_save(Broken())
    saved = json.loads(scan.LATEST.read_text())
    assert saved["status"] == "DATA ERROR" and saved["best"] is None


def test_rounding():
    assert scan.round_step(1.23456, "0.001", ROUND_FLOOR) == 1.234
    assert scan.round_step(1.23456, "0.001", ROUND_CEILING) == 1.235


def test_live_history_matches_backtest():
    def e(entry, exit_, r):
        return dict(symbol="A", entry_time=entry, exit_time=exit_, side=1, r=r, loss_frac=0.05,
                    strength=0.5, cost_r=0.04, reason="x")
    ev = pd.DataFrame([e(0, 10, 2.0), e(5, 12, 9.0), e(10, 20, 1.0), e(30, 40, 0.0)])
    live = scan.S.history_score(scan.past_results(ev[ev.entry_time < 30], 30))
    assert live == pytest.approx(M.add_scores(ev).hist_r.iloc[-1])


def test_shortlist_skips_coins_that_move_together():
    rng = np.random.default_rng(0)
    a, b = np.cumprod(1 + rng.normal(0, 0.01, 180)), np.cumprod(1 + rng.normal(0, 0.01, 180))
    closes = {"A": pd.Series(a), "A2": pd.Series(a * 2), "B": pd.Series(b)}
    s = [{"symbol": x, "side": "LONG", "score": sc} for x, sc in (("A", 90), ("A2", 80), ("B", 70))]
    assert [x["symbol"] for x in scan.shortlist(s, closes)] == ["A", "B"]


@pytest.mark.parametrize("side,stop,target,candle,expected", [
    ("LONG", 95, 110, [0, 100, 111, 94, 100], (95, 60_000, "stop")),    # both hit: stop first
    ("LONG", 95, 110, [0, 90, 91, 89, 90], (90, 0, "stop_gap")),
    ("SHORT", 105, 90, [0, 100, 101, 89, 90], (90, 60_000, "target")),
    ("SHORT", 105, 90, [0, 100, 106, 99, 100], (105, 60_000, "stop")),
])
def test_paper_exits(side, stop, target, candle, expected):
    assert paper.find_exit({**TRADE, "side": side, "stop": stop, "target": target}, [candle]) == expected


def test_paper_time_exit():
    t = {**TRADE, "exit_by": 60_000}
    assert paper.find_exit(t, [[0, 100, 101, 99, 100], [60_000, 101, 120, 80, 90]]) == (101, 60_000, "time")


class FakeClient:
    def __init__(self, candles):
        self.candles = candles

    def server_time(self):
        return 10 * paper.MINUTE

    def klines(self, symbol, interval, start, **_):
        return [c for c in self.candles if c[0] >= start]

    def funding(self, symbol, start):
        return [{"fundingTime": 30_000, "fundingRate": "0.001"}]


def test_paper_close_includes_all_costs():
    state = {"equity": 10_000.0, "open": dict(TRADE), "closed": [], "last_bar": 0}
    candles = [[0, "100", "101", "99", "100"], [60_000, "100", "101", "94", "95"]]
    paper.update_open(FakeClient(candles), state, lambda: None)
    expected = -5 * 10 - 1000 * (scan.S.round_trip_cost() + 0.001)
    assert state["open"] is None
    assert state["closed"][0]["pnl"] == pytest.approx(expected)
    assert state["closed"][0]["account_return"] == pytest.approx(expected / 10_000)
    assert state["equity"] == pytest.approx(10_000 + expected)


def test_paper_stops_on_missing_minutes():
    state = {"equity": 10_000.0, "open": dict(TRADE), "closed": [], "last_bar": 0}
    candles = [[0, "100", "101", "99", "100"], [120_000, "100", "101", "94", "95"]]
    with pytest.raises(DataError):
        paper.update_open(FakeClient(candles), state, lambda: None)
    assert state["open"] is not None


def test_paper_only_opens_fresh_approved_trades_once():
    good = {"status": "LONG", "approved": True, "fresh": True, "bar_close": 5, "scanned_at": 90_000, "best": TRADE}

    def opened(scan_result, research=False, **state):
        s = {"equity": 1.0, "open": None, "closed": [], "last_bar": 0, **state}
        return paper.maybe_open(s, scan_result, research)
    assert opened(good)
    assert not opened({**good, "fresh": False})
    assert not opened({**good, "fresh": False}, research=True)
    assert not opened({**good, "approved": False})
    assert opened({**good, "approved": False}, research=True)
    assert not opened({**good, "status": "DATA ERROR"}, research=True)
    assert not opened(good, open=TRADE)
    assert not opened(good, last_bar=5)
    stops = [{"symbol": x, "exit_time": 1, "reason": "stop", "account_return": -0.005} for x in "ABC"]
    assert opened(good, closed=stops[:2])
    assert not opened(good, closed=stops)                             # paused after 3 stop-losses
    assert not opened(good, closed=stops, research=True)
    assert not opened(good, closed=[{**stops[0], "symbol": "X"}])     # same coin too soon


INFO = {"filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                    {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.1", "minQty": "0.1", "maxQty": "100000"},
                    {"filterType": "MIN_NOTIONAL", "notional": "5"}]}
BREAKOUT = {"kind": "breakout", "breakout": 20, "stop_atr": 2.0, "target_r": 2.0}


@pytest.mark.parametrize("values", [(0.5, 0.1, 0.05), (1.0, 2.0, 0.0), (0.0, -2.0, 0.5)])
def test_score_parts_add_up_to_the_real_score(values):
    assert sum(scan.score_parts(*values).values()) == pytest.approx(scan.S.score(*values))


def watch_frame(**changes):
    row = dict(high=105.0, low=95.0, close=100.0, atr=2.0, days=500.0, median_volume=1e9,
               d_close=100.0, ema_fast=99.0, ema_slow=98.0, btc_trend=1.0)
    return pd.DataFrame([{**row, **changes}] * 30)


def test_watch_level_needs_a_trend_and_enough_volume():
    assert scan.watch_level(watch_frame(), BREAKOUT) == (1, 105.0, 2.5)
    assert scan.watch_level(watch_frame(d_close=90.0, ema_fast=97.0, btc_trend=-1.0), BREAKOUT) == (-1, 95.0, 2.5)
    assert scan.watch_level(watch_frame(d_close=90.0, ema_fast=97.0), BREAKOUT) is None  # against BTC's trend
    assert scan.watch_level(watch_frame(btc_trend=0.0), BREAKOUT) is None
    assert scan.watch_level(watch_frame(d_close=90.0), BREAKOUT) is None        # mixed trend
    assert scan.watch_level(watch_frame(median_volume=1.0), BREAKOUT) is None
    assert scan.watch_level(watch_frame(ema_slow=np.nan), BREAKOUT) is None
    assert scan.watch_level(watch_frame(), {**BREAKOUT, "kind": "pullback"}) is None


def test_fill_list_shows_similar_coins_then_the_closest_watch_coins():
    class Books:
        def get(self, path, symbol):
            if symbol == "BROKEN":
                raise DataError("offline")
            wide = symbol == "WIDE"
            return {"bidPrice": "99.0" if wide else "99.99", "askPrice": "100.01"}
    top, similar = {"symbol": "TOP", "score": 90}, {"symbol": "SIM", "score": 80}
    watch = [(3.0, "FAR", 1, 105.0, 2.0), (0.1, "BROKEN", 1, 101.0, 2.0), (0.2, "WIDE", 1, 101.0, 2.0),
             (1.0, "NEAR", -1, 99.0, 2.0)]
    symbols = {name: INFO for name in ("FAR", "BROKEN", "WIDE", "NEAR")}

    def fill(top_list, setups):
        return scan.fill_list(Books(), top_list, setups, watch, symbols, BREAKOUT, 10_000)
    out = fill([top], [similar, top])
    assert [(x["symbol"], x["kind"]) for x in out] == [("SIM", "similar"), ("NEAR", "watch")]
    near = out[1]
    assert near["target"] < near["entry"] < near["stop"] and near["planned_loss"] <= 50
    assert [x["symbol"] for x in fill([top], [top])] == ["NEAR", "FAR"]
    assert fill([top] * 3, [top, similar]) == []


def test_paper_trailing_stop_moves_only_at_4h_closes_and_survives_a_restart():
    bar = C.BAR_MS
    t = {**TRADE, "target": 1000.0, "trail_dist": 5.0}
    # Price reaches 120 during the first 4h candle. The stop stays at 95 until that candle closes.
    assert paper.find_exit(t, [[60_000, 100, 120, 99, 118], [120_000, 118, 119, 96, 97]]) is None
    assert t["stop"] == 95.0 and t["best"] == 120.0
    # At the next 4h candle the stop moves to 115, so a fall to 110 exits at 115 for a profit.
    assert paper.find_exit(t, [[bar, 116, 117, 110, 111]]) == (115.0, bar + 60_000, "trail")
    # Trades opened before the trailing stop existed keep their fixed stop.
    old = {**TRADE, "target": 1000.0}
    assert paper.find_exit(old, [[60_000, 100, 120, 99, 118], [bar, 116, 117, 110, 111]]) is None
