"""Tests for Gemini's own scan. These use fake replies and never call Gemini or Binance."""
import json
import time

import pytest

from analyzer import config as C
from analyzer import gemini_scan as G
from analyzer import scan, state
from analyzer.binance import BlockedError, DataError

NOW = 1_800_000_000_000 // C.DAY_MS * C.DAY_MS + 5 * 3_600_000 + 1234
NAMES = ("AUSDT", "BUSDT", "CUSDT", "DUSDT")
FILTERS = [{"filterType": "PRICE_FILTER", "tickSize": "0.01"},
           {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.1", "minQty": "0.1", "maxQty": "100000"},
           {"filterType": "MIN_NOTIONAL", "notional": "5"}]


class FakeBinance:
    def __init__(self):
        self.missing_candle, self.blocked = False, False

    def server_time(self):
        return NOW

    def symbols(self):
        old = {"status": "TRADING", "onboardDate": 0, "filters": FILTERS}
        return {**{s: old for s in NAMES}, "FLATUSDT": old, "NEWUSDT": {**old, "onboardDate": NOW},
                "DEADUSDT": {**old, "status": "SETTLING"}}

    def get(self, path, symbol=None):
        if self.blocked:
            raise BlockedError("refused")
        if symbol:
            return {"bidPrice": "99.99", "askPrice": "100.01", "openInterest": "5"}
        names = [*NAMES, "FLATUSDT", "NEWUSDT", "DEADUSDT", "TSLAUSDT"]
        if path.endswith("24hr"):
            return [{"symbol": s, "lastPrice": "100", "quoteVolume": "1e9", "priceChangePercent": "1",
                     "highPrice": "100.1" if s == "FLATUSDT" else "105", "lowPrice": "100"} for s in names]
        return [{"symbol": s, "bidPrice": "99.99", "askPrice": "100.01", "lastFundingRate": "0.0001"} for s in names]

    def klines(self, symbol, interval, start, end, limit):
        step = {"1h": 1, "4h": 4, "1d": 24}[interval] * 3_600_000
        assert end + step <= NOW < end + 2 * step  # only closed candles, up to the newest one
        rows = [[t, "100", "101", "99", "100", "1", t + step - 1, "5000000"] for t in range(start, end + 1, step)]
        return rows[:-1] if self.missing_candle else rows

    def funding(self, symbol, start):
        return [{"fundingRate": "0.0001"}]


@pytest.fixture(autouse=True)
def safe_files(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "RESULTS", tmp_path)
    monkeypatch.setattr(scan, "LATEST", tmp_path / "scan.json")
    monkeypatch.setattr(G, "MIN_COMPARED", 3)
    monkeypatch.setattr(G, "setting", lambda name: "secret-key" if name == "GEMINI_API_KEY" else None)


def make_tools(check_candles=True):
    t = G.Tools(FakeBinance())
    t.load_market()
    if check_candles:
        for s in NAMES[:3]:
            for interval in ("4h", "1d"):
                assert "candles" in t.run("get_candles", {"symbol": s, "interval": interval})
    return t


def pick(symbol="AUSDT", **changes):
    return {"symbol": symbol, "side": "LONG", "stop": 95.0, "target": 110.0, "opinion_score": 40,
            "reason": "Up trend.", **changes}


def three(**changes):
    return {"picks": [pick(**changes), pick("BUSDT"), pick("CUSDT", side="SHORT", stop=105.0, target=90.0)]}


def test_market_leaves_out_unsuitable_coins():
    assert list(make_tools(False).market) == list(NAMES)  # no stablecoin, new, delisted or stock contracts


def test_only_approved_tools_coins_and_complete_candles_work():
    t = make_tools(False)
    for name, args in (("place_order", {}), ("load_market", {}), ("get_candles", {"symbol": "TSLAUSDT", "interval": "4h"}),
                       ("get_candles", {"symbol": "AUSDT", "interval": "1m"}), ("get_candles", "not json"),
                       ("get_candles", {"symbol": ["AUSDT"], "interval": "4h"}), ("get_candles", [])):
        assert "error" in t.run(name, args), name
    assert t.data_calls == 0
    assert "funding_last_3_days_pct" in t.run("get_futures_info", json.dumps({"symbol": "AUSDT"}))
    t.client.missing_candle = True
    assert "error" in t.run("get_candles", {"symbol": "AUSDT", "interval": "4h"}) and not t.seen


def test_data_requests_are_limited():
    t = make_tools(False)
    for _ in range(G.MAX_DATA_CALLS):
        assert "error" not in t.run("get_candles", {"symbol": "AUSDT", "interval": "1h"})
    assert "limit" in t.run("get_candles", {"symbol": "AUSDT", "interval": "1h"})["error"]


def test_valid_ideas_use_live_prices_and_python_sizing():
    t = make_tools()
    assert t.run("submit_picks", three()) == {"accepted": True}
    assert [(p["symbol"], p["entry"]) for p in t.picks] == [("AUSDT", 100.01), ("BUSDT", 100.01), ("CUSDT", 99.99)]
    assert all(0 < p["planned_loss"] <= 50 for p in t.picks)


@pytest.mark.parametrize("changes", [
    {"symbol": "DUSDT"},                        # its candles weren't checked
    {"symbol": "BUSDT"},                        # the same coin twice
    {"side": "BUY"}, {"stop": 101.0}, {"target": 99.0}, {"stop": 50.0, "target": 200.0},
    {"stop": 99.9}, {"target": 101.0}, {"stop": float("nan")}, {"stop": "95"}, {"stop": True},
    {"opinion_score": 101}, {"opinion_score": True}, {"reason": " "},
])
def test_bad_ideas_are_rejected(changes):
    t = make_tools()
    assert "error" in t.run("submit_picks", three(**changes)) and t.picks is None
    assert "error" in t.run("submit_picks", {"picks": [pick()]})


def test_tool_loop_returns_errors_and_keeps_every_step(monkeypatch):
    t = make_tools()
    thought = {"type": "thought", "signature": "abc"}
    replies = [
        {"steps": [thought, {"type": "function_call", "id": "1", "name": "get_market", "arguments": {}},
                   {"type": "function_call", "id": "2", "name": "submit_picks", "arguments": {"picks": []}}]},
        {"steps": [{"type": "function_call", "id": "3", "name": "submit_picks", "arguments": three()}]}]
    sent = []

    def post(body, key, seconds):
        sent.append(json.loads(json.dumps(body)))
        return replies[len(sent) - 1]
    monkeypatch.setattr(G, "post_gemini", post)
    assert len(G.ask_for_picks(t, "secret-key", "m")) == 3
    assert thought in sent[1]["input"] and sent[1]["store"] is False and sent[1]["tools"]
    results = [s for s in sent[1]["input"] if s["type"] == "function_result"]
    assert [r["call_id"] for r in results] == ["1", "2"] and "exactly 3" in results[1]["result"][0]["text"]
    assert "secret-key" not in json.dumps(sent)


@pytest.mark.parametrize("reply", [{}, [], {"steps": ["x"]}, {"steps": [{"type": "model_output"}]}])
def test_unexpected_replies_stop_the_gemini_scan(monkeypatch, reply):
    monkeypatch.setattr(G, "post_gemini", lambda *a: reply)
    with pytest.raises(G.ReviewError):
        G.ask_for_picks(make_tools(), "k", "m")


def test_gemini_requests_are_limited(monkeypatch):
    calls = []
    monkeypatch.setattr(G, "post_gemini", lambda *a: calls.append(1) or {
        "steps": [{"type": "function_call", "id": "1", "name": "get_market"}]})
    with pytest.raises(G.ReviewError):
        G.ask_for_picks(make_tools(), "k", "m")
    assert len(calls) == G.MAX_ROUNDS


def test_failures_replace_old_ideas_but_never_change_pythons_result(monkeypatch):
    scan.LATEST.write_text('{"scanned_at": 5, "status": "NO TRADE"}')
    monkeypatch.setattr(G, "ask_for_picks", lambda *a: [pick()])
    assert G.run_and_save(5, client=FakeBinance())["picks"]
    for error in (G.ReviewError("busy"), DataError("offline"), RuntimeError("bug secret-key")):
        def fail(*a, error=error):
            raise error
        monkeypatch.setattr(G, "ask_for_picks", fail)
        r = G.run_and_save(5, client=FakeBinance())
        assert r["error"] and not r["picks"] and state.gemini_view()["picks"] == []
        assert "secret-key" not in G.result_file().read_text()
    assert scan.LATEST.read_text() == '{"scanned_at": 5, "status": "NO TRADE"}'
    assert len(G.log_file().read_text().splitlines()) == 1


def test_a_binance_block_stops_everything():
    t = make_tools()
    t.client.blocked = True
    with pytest.raises(BlockedError):
        t.run("get_futures_info", {"symbol": "AUSDT"})


def test_old_ideas_expire_and_are_hidden_after_a_new_scan(monkeypatch):
    t = make_tools()
    t.run("submit_picks", three())
    monkeypatch.setattr(G, "ask_for_picks", lambda *a: t.picks)
    G.run_and_save(5, client=FakeBinance())
    scan.LATEST.write_text('{"scanned_at": 5, "status": "NO TRADE", "message": "m"}')
    v = state.gemini_view()
    assert [p["rank"] for p in v["picks"]] == [1, 2, 3] and not v["expired"]
    assert all("tradeable" not in p and p["target_profit"] > 0 for p in v["picks"])
    assert state.gemini_view(time.time() * 1000 + 31 * 60_000)["expired"]
    scan.LATEST.write_text('{"scanned_at": 6}')
    assert state.gemini_view() is None


def test_gemini_must_compare_enough_coins(monkeypatch):
    assert G.MAX_DATA_CALLS >= 2 * 8  # there's enough data allowance to compare 8 coins
    t = make_tools()
    monkeypatch.setattr(G, "MIN_COMPARED", 4)
    t.run("get_candles", {"symbol": "DUSDT", "interval": "4h"})  # 1d is still missing
    assert "compared 3 coins" in t.run("submit_picks", three())["error"] and t.picks is None
    t.run("get_candles", {"symbol": "DUSDT", "interval": "1d"})
    assert t.run("submit_picks", three()) == {"accepted": True}
