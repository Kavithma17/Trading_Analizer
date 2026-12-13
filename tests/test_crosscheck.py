"""Tests for the cross-check. These never call Gemini or Binance."""
import json

import numpy as np
import pytest

from analyzer import config as C
from analyzer import crosscheck as X
from analyzer import gemini_scan, review, scan, state
from analyzer import strategy as S
from analyzer.binance import DataError
from test_core import fake_coin, market

BAR = 1_800_000_000_000 // C.BAR_MS * C.BAR_MS
MINUTE = 60_000
IDEA = {"symbol": "XUSDT", "side": "LONG", "entry": 100.0, "stop": 95.0, "target": 110.0, "qty": 9.6,
        "planned_loss": 49.92, "score": 60.0}


@pytest.fixture(autouse=True)
def safe_files(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "RESULTS", tmp_path)
    monkeypatch.setattr(C, "DATA", tmp_path)
    monkeypatch.setattr(scan, "LATEST", tmp_path / "scan.json")
    monkeypatch.setattr(review, "REVIEW", tmp_path / "review.json")
    monkeypatch.setattr(state, "VERDICT", tmp_path / "verdict.json")
    monkeypatch.setattr(scan, "load_verdict", lambda timeframe="4h": (True, {}, "ok"))


@pytest.mark.parametrize("params", C.PARAM_GRID, ids=str)
def test_checks_match_the_real_signal_code(params):
    df, fund = fake_coin()
    f = S.features(S.to_grid(df), fund * 8, market=market())  # bigger funding rates, so that check sometimes fails
    real = S.signals(f, params).side
    rng = np.random.default_rng(3)
    rows = {f.index.get_loc(t) for t in real.index[:40]} | {int(i) for i in rng.integers(100, len(f), 60)}
    found = 0
    for i in rows:
        for side in (1, -1):
            checks = X.entry_checks(f.iloc[:i + 1], side, params)
            assert len(checks) == 8
            passed = all(ok for _, ok in checks)
            assert passed == (real.get(f.index[i], 0) == side), (i, side, checks)
            found += passed
    assert found > 0


def test_trade_checks_find_each_problem():
    f = fake_coin(50)[0].assign(atr=2.5, close=100.0)
    params, book = {"stop_atr": 2.0, "target_r": 2.0}, {"bidPrice": "99.99", "askPrice": "100.01"}

    def failed(idea=IDEA, book=book):
        return [n for n, ok in X.trade_checks(f, idea, 1, params, book, 0.01, 10_000) if not ok]
    assert failed() == []
    assert "Stop and target match the backtested rules" in failed({**IDEA, "target": 120.0})
    assert "Stop and target match the backtested rules" in failed({**IDEA, "stop": 105.0})
    assert "Position size and planned loss within limits" in failed({**IDEA, "qty": 50.0})
    assert "Bid/ask spread is small enough" in failed(book={"bidPrice": "99", "askPrice": "101"})
    assert "Price hasn't moved too far since the 4h close" in failed(book={"bidPrice": "102.0", "askPrice": "102.01"})
    with pytest.raises(DataError):
        failed(book={"bidPrice": "0", "askPrice": "1"})


def save(ok=True, kind="setup", pick=IDEA, opinion="DISAGREE", **cross):
    setup = [IDEA] if kind == "setup" else []
    extras = [] if kind == "setup" else [{**IDEA, "kind": kind, "score": None, "distance_pct": 0.01}]
    scan.LATEST.write_text(json.dumps({
        "status": "LONG", "message": "m", "approved": True, "fresh": True, "bar_close": BAR,
        "scanned_at": BAR + MINUTE, "shortlist": setup, "extras": extras}))
    gemini_scan.result_file().write_text(json.dumps({
        "for_scan": BAR + MINUTE, "scanned_at": BAR + 2 * MINUTE, "model": "m", "error": None,
        "coins_checked": [], "data_calls": 0, "picks": [{**pick, "opinion_score": 99, "reason": "r"}]}))
    row = {"side": "LONG", "checks": [{"name": "Rule", "ok": ok}]}
    X.result_file().write_text(json.dumps({
        "for_scan": BAR + MINUTE, "bar_close": BAR, "error": None, "opinion_error": None,
        "python": {"XUSDT": row}, "gemini": {"XUSDT": row},
        "opinions": {"XUSDT": {"opinion": opinion, "reason": "r"}}, **cross}))


def verdicts(minutes=5):
    now = BAR + minutes * MINUTE
    return state.scan_view(now)["coins"][0]["verdict"], state.gemini_view(now)["picks"][0]["verdict"]


def test_recommended_needs_every_check_and_a_current_python_signal(monkeypatch):
    for opinion in X.OPINIONS:  # Gemini's opinion never changes the result
        save(opinion=opinion)
        assert all(v["recommended"] and v["passed"] == v["total"] == 3 for v in verdicts())
    save(ok=False)
    assert all(not v["recommended"] and v["passed"] == 2 and "Rule" in v["why"] for v in verdicts())
    for kind in ("similar", "watch"):
        save(kind=kind)
        assert all(not v["recommended"] and v["passed"] == v["total"] for v in verdicts())
    save()
    assert not any(v["recommended"] for v in verdicts(minutes=31))
    monkeypatch.setattr(scan, "load_verdict", lambda timeframe="4h": (False, {}, "failed"))
    assert all(not v["recommended"] and "backtest" in v["why"] for v in verdicts())


def test_missing_old_or_mismatched_checks_are_never_recommended():
    for cross in ({"for_scan": 1}, {"python": {}, "gemini": {}}, {"python": {"XUSDT": {"error": "offline"}}, "gemini": {}},
                  {name: {"XUSDT": {"side": "SHORT", "checks": [{"name": "Rule", "ok": True}]}} for name in ("python", "gemini")},
                  {name: {"XUSDT": {"side": "LONG", "checks": []}} for name in ("python", "gemini")}):
        save(**cross)
        assert all(not v["recommended"] and v["passed"] is None for v in verdicts()), cross


def test_opinions_are_checked():
    def reply(**changes):
        return json.dumps({"reviews": [{"symbol": "XUSDT", "opinion": "AGREE", "reason": "Up.", **changes}]})
    assert X.parse_opinions(reply(), ["XUSDT"])["XUSDT"]["opinion"] == "AGREE"
    for bad in (reply(symbol="Y"), reply(opinion="BUY"), reply(reason=" "), reply(reason=5), "[]", "{", '{"reviews": [1]}'):
        with pytest.raises(review.ReviewError):
            X.parse_opinions(bad, ["XUSDT"])


def test_gemini_gets_candles_but_no_account_data(monkeypatch):
    prompts = []
    monkeypatch.setattr(X, "setting", lambda name: "secret-key" if name == "GEMINI_API_KEY" else None)
    monkeypatch.setattr(X, "closed_candles", lambda c, s, i: {"interval": i, "candles": []})

    def ask(prompt, key, model, schema):
        prompts.append(prompt)
        return json.dumps({"reviews": [{"symbol": "XUSDT", "opinion": "UNSURE", "reason": "Mixed."}]})
    monkeypatch.setattr(X, "ask_gemini", ask)
    assert X.gemini_opinions(None, [{**IDEA, "kind": "watch"}])["XUSDT"]["opinion"] == "UNSURE"
    sent = prompts[0].split("IDEAS AND DATA:")[1]
    assert '"has_signal":false' in sent and '"4h"' in sent and '"1d"' in sent
    assert not any(x in sent for x in ("qty", "planned_loss", "score", "secret-key"))


class FakeClient:
    def server_time(self):
        return BAR

    def symbols(self):
        return {}


def test_errors_are_saved_without_stopping_or_changing_the_scan(monkeypatch):
    result = {"scanned_at": 5, "bar_close": BAR, "params": C.PARAM_GRID[0], "shortlist": [IDEA], "extras": []}
    before = json.dumps(result)

    def fail(*a):
        raise RuntimeError("bug secret-key")
    monkeypatch.setattr(X, "gemini_opinions", fail)
    out = X.run_and_save(result, {"picks": [IDEA]}, 10_000, FakeClient())
    assert out["error"] is None and "RuntimeError" in out["opinion_error"]
    assert "error" in out["python"]["XUSDT"] and "error" in out["gemini"]["XUSDT"]
    monkeypatch.setattr(X, "check_idea", fail)
    assert "RuntimeError" in X.run_and_save(result, {"picks": []}, 10_000, FakeClient())["error"]
    assert json.dumps(result) == before and "secret-key" not in X.result_file().read_text()
