"""Tests for mistakes that could make backtest results look better than they are."""
import numpy as np
import pandas as pd
import pytest

from analyzer import config as C
from analyzer import protections as P
from analyzer import simulate as M
from analyzer import strategy as S
from analyzer.binance import DataError
from analyzer.data import check_klines

T0 = 1_609_459_200_000  # 2021-01-01 00:00 UTC
PARAMS = {"kind": "breakout", "breakout": 20, "stop_atr": 2.0, "target_r": 2.0}
KINDS = [C.PARAM_GRID[0], {"kind": "pullback", "rsi": 45, "stop_atr": 2.0, "target_r": 2.0},
         {"kind": "reversion", "band": 2.0, "stop_atr": 2.0, "target_r": 1.0}]


def market(n=3000):
    """A fake BTC whose daily trend goes up and down every few months."""
    t = np.arange(n)
    close = 100 * np.exp(0.4 * np.sin(t / 300))
    df = pd.DataFrame({"open": close, "high": close, "low": close, "close": close, "quote_volume": 1e9},
                      index=pd.Index(T0 + t * C.BAR_MS, name="open_time"))
    return S.daily_features(df)


def fake_coin(n=3000, seed=1):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.012, n)))
    open_ = np.concatenate([[100.0], close[:-1]])
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.006, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.006, n))
    idx = pd.Index(T0 + np.arange(n) * C.BAR_MS, name="open_time")
    df = pd.DataFrame({"open": open_, "high": high, "low": low, "close": close,
                       "quote_volume": rng.lognormal(17, 0.6, n)}, index=idx)
    ft = np.arange(T0, T0 + n * C.BAR_MS, 2 * C.BAR_MS)
    return df, pd.Series(rng.normal(0.0001, 0.0001, len(ft)), index=ft)


@pytest.mark.parametrize("params", KINDS, ids=lambda p: p["kind"])
def test_no_lookahead(params):
    """Adding future data must not change past features or signals."""
    df, fund = fake_coin()
    m = market()
    full = S.features(S.to_grid(df), fund, market=m)
    full_sig = S.signals(full, params)
    assert len(full_sig) > 5 and set(full_sig.side) == {1, -1}
    assert full_sig.strength.between(0, 1).all()
    for cut in (1500, 1501, 1502, 1503, 1504, 1505, 2222, 2999):
        past = df.iloc[:cut]
        end = past.index[-1] + C.BAR_MS
        part = S.features(S.to_grid(past), fund[fund.index <= end], market=m)
        pd.testing.assert_frame_equal(part, full.iloc[:cut], check_freq=False)
        pd.testing.assert_frame_equal(S.signals(part, params), full_sig[full_sig.index <= past.index[-1]],
                                      check_freq=False)


def bars(*rows):
    return [np.array(x, dtype=float) for x in zip(*rows)]


def test_stop_counts_first_when_both_hit():
    o, h, l, c = bars((100, 101, 99, 100), (100, 125, 85, 100))
    assert M.simulate_signal(o, h, l, c, 0, 1, 10, 20) == (100, 90, 1, "stop")
    assert M.simulate_signal(o, h, l, c, 0, -1, 10, 20) == (100, 110, 1, "stop")


def test_gap_past_stop_uses_worse_price():
    o, h, l, c = bars((100, 101, 99, 100), (100, 101, 99, 100), (80, 82, 79, 81))
    assert M.simulate_signal(o, h, l, c, 0, 1, 10, 20) == (100, 80, 2, "stop_gap")


def test_gap_past_target_gets_no_extra_profit():
    o, h, l, c = bars((100, 101, 99, 100), (100, 101, 99, 100), (130, 131, 129, 130))
    assert M.simulate_signal(o, h, l, c, 0, 1, 10, 20) == (100, 120, 2, "target")


def test_entry_is_next_open_and_time_exit():
    n = C.MAX_HOLD_BARS + 5
    o, h, l, c = bars(*[(100 + i * 0.01, 101, 99, 100) for i in range(n)])
    entry, exit_, j, reason = M.simulate_signal(o, h, l, c, 0, 1, 10, 20)
    assert (entry, j, reason) == (o[1], C.MAX_HOLD_BARS, "time")
    assert M.simulate_signal(o, h, l, c, n - 1, 1, 10, 20) is None


def test_dead_candles_removed_and_gaps_not_filled():
    df, _ = fake_coin(50)
    df.iloc[40:, df.columns.get_loc("quote_volume")] = 0
    assert len(S.trim_dead(df)) == 40
    grid = S.to_grid(df.drop(df.index[10]))
    assert len(grid) == 50 and np.isnan(grid.close.iloc[10])


def test_bad_candles_rejected():
    df, _ = fake_coin(10)
    bad = df.copy()
    bad.iloc[3, bad.columns.get_loc("high")] = bad.low.iloc[3] * 0.5
    with pytest.raises(DataError):
        check_klines(bad, "X")
    with pytest.raises(DataError):
        check_klines(pd.concat([df, df.iloc[-1:]]), "X")


def event(sym, entry, exit_, r, strength=0.5):
    return dict(symbol=sym, entry_time=entry, exit_time=exit_, side=1, r=r, loss_frac=0.05,
                strength=strength, cost_r=0.04, reason="x")


def test_history_uses_only_closed_trades():
    ev = M.add_scores(pd.DataFrame([event("A", 0, 10, 2.0), event("A", 5, 12, 9.0),
                                    event("A", 10, 20, 1.0), event("A", 15, 25, 1.0)]))
    k = C.HISTORY_SHRINK_TRADES
    # The overlapping trade (9R) never counts. The first counts once it has closed.
    assert ev.hist_r.tolist() == pytest.approx([0, 0, 2 / (1 + k), 2 / (1 + k)])


def test_one_position_and_best_score_first():
    ev = M.add_scores(pd.DataFrame([event("A", 0, 10, 1.0, 0.2), event("B", 0, 10, -1.0, 0.9),
                                    event("C", 5, 9, 1.0), event("D", 10, 20, 1.0)]))
    history = []
    picked = M.portfolio(ev, 0, 100, history)
    assert picked.symbol.tolist() == ["B", "D"] and history[-1]["exit_time"] == 20
    again = M.portfolio(ev, 0, 100, rng=np.random.default_rng(0))
    assert len(again) == 2 and set(again.symbol) <= {"A", "B", "D"}


def test_stop_loss_risks_half_percent_including_costs():
    size = S.position(10_000, 100, 95)
    assert size * (0.05 + S.round_trip_cost()) == pytest.approx(50)
    assert S.position(10_000, 100, 99.99) == 20_000  # 2x limit


def test_costs_lower_results_but_not_exits():
    df, fund = fake_coin()
    f = S.features(S.to_grid(df), fund, market=market())
    end = int(f.index[-1]) + C.BAR_MS
    a, b = M.build_events("X", f, fund, PARAMS, end), M.build_events("X", f, fund, PARAMS, end, 2.0)
    assert len(a) > 20
    assert (a.exit_time == b.exit_time).all()
    assert (b.r * b.loss_frac < a.r * a.loss_frac).all()
    stops = a[a.reason == "stop"]
    assert (stops.r <= -1 + 1e-9).all()  # a stop-out never loses less than planned


def closed(sym, day, reason="stop", ret=-0.005):
    return {"symbol": sym, "exit_time": day * C.DAY_MS, "reason": reason, "account_return": ret}


def test_stop_guard_pauses_after_three_recent_stops():
    h = [closed("A", 1), closed("B", 3), closed("C", 5, "stop_gap")]
    assert P.pause_until(h[:2]) == 0
    assert P.pause_until(h) == 5 * C.DAY_MS + C.STOP_GUARD_PAUSE_MS
    assert P.pause_until([closed("A", 1), closed("B", 9), closed("C", 10)]) == 0  # the first is too old
    assert P.pause_until([]) == 0


def test_drawdown_guard_uses_only_recent_trades():
    h = [closed("A", 1, "time", 0.02), closed("B", 10, "time", -0.02), closed("C", 20, "time", -0.025)]
    assert P.pause_until(h) == 20 * C.DAY_MS + C.DRAWDOWN_PAUSE_MS
    assert P.pause_until([closed("A", 1, "time", -0.03), closed("B", 40, "time", -0.02)]) == 0


def test_portfolio_waits_before_trading_same_coin_and_carries_history():
    d = C.DAY_MS
    ev = M.add_scores(pd.DataFrame([event("A", 0, d, 1.0), event("A", d, d + 5, 1.0),
                                    event("A", 2 * d, 2 * d + 5, 1.0)]))
    assert M.portfolio(ev, 0, 9 * d).entry_time.tolist() == [0, 2 * d]
    history = []
    M.portfolio(ev, 0, d, history)
    assert M.portfolio(ev, d, 9 * d, history).entry_time.tolist() == [2 * d]


@pytest.mark.parametrize("timeframe", ["15m", "1h", "1d"])
def test_other_timeframes_have_no_lookahead(timeframe):
    """The same rules on other candle sizes: the daily trend uses only complete days."""
    bar_ms = C.TIMEFRAMES[timeframe]
    n = 400 if timeframe == "1d" else 3000
    df, fund = fake_coin(n)
    df.index = pd.Index(T0 + np.arange(n) * bar_ms, name="open_time")
    fund.index = np.arange(T0, T0 + len(fund) * 8 * 3_600_000, 8 * 3_600_000)[:len(fund)]
    m = S.daily_features(S.to_grid(df, bar_ms), bar_ms)
    full = S.features(S.to_grid(df, bar_ms), fund, bar_ms, m)
    assert full.ema_slow.notna().any()
    assert (full.close_time - full.index == bar_ms).all()
    for cut in (n // 2, n // 2 + 1, n - 1):
        past = df.iloc[:cut]
        end = past.index[-1] + bar_ms
        part = S.features(S.to_grid(past, bar_ms), fund[fund.index <= end], bar_ms, m)
        pd.testing.assert_frame_equal(part, full.iloc[:cut], check_freq=False)


def test_hold_limit_is_seven_days_on_every_timeframe():
    for timeframe, bar_ms in C.TIMEFRAMES.items():
        assert (C.MAX_HOLD_MS // bar_ms) * bar_ms == 7 * C.DAY_MS, timeframe
    assert C.MAX_HOLD_BARS == 42


def test_only_the_default_timeframe_can_be_approved(monkeypatch):
    from analyzer import scan
    monkeypatch.setattr(scan, "_load_verdict", lambda: (True, C.PARAM_GRID[0], "Passed every check"))
    assert scan.load_verdict()[0] is True
    for timeframe in set(C.TIMEFRAMES) - {C.DEFAULT_TIMEFRAME}:
        assert scan.load_verdict(timeframe)[0] is False
    assert scan.age_limit_min("15m") == 15 and scan.age_limit_min("4h") == C.LIVE_MAX_SIGNAL_AGE_MIN


def test_signals_follow_btc_trend_and_need_it():
    df, fund = fake_coin()
    grid = S.to_grid(df)
    with_btc = S.features(grid, fund, market=market())
    sig = S.signals(with_btc, PARAMS)
    assert len(sig) > 5
    assert (with_btc.loc[sig.index, "btc_trend"] == sig.side).all()
    assert S.signals(S.features(grid, fund), PARAMS).empty  # no BTC data means no signals


def test_btc_trend_uses_only_finished_days():
    m = market()
    day_end = int(m.index[100])
    before, at = S.btc_trend(m, np.array([day_end - 1, day_end]))
    m2 = m.copy()
    m2.iloc[100:, m2.columns.get_loc("d_close")] *= 10  # change the day that ends at day_end, and later
    assert S.btc_trend(m2, np.array([day_end - 1]))[0] == before
    assert np.isnan(S.btc_trend(m, np.array([day_end + 2 * C.DAY_MS + int(m.index[-1])]))[0])


def test_trailing_stop_follows_price_and_never_looks_ahead():
    # Long from 100 with a 10 stop: price climbs to 130, then falls back.
    o, h, l, c = bars((100, 100, 100, 100), (100, 110, 99, 110), (110, 130, 109, 128), (128, 129, 115, 116))
    # The stop moves to 100 after candle 1 and to 120 after candle 2, so candle 3 exits at 120.
    assert M.simulate_signal(o, h, l, c, 0, 1, 10, 50, trail=10) == (100, 120, 3, "trail")
    # Without a trail, the same prices don't exit.
    assert M.simulate_signal(o, h, l, c, 0, 1, 10, 50)[3] in ("data_end", "time")
    # A candle that makes a new high AND falls through the old stop uses the old stop only.
    o, h, l, c = bars((100, 100, 100, 100), (100, 140, 95, 100))
    assert M.simulate_signal(o, h, l, c, 0, 1, 10, 50, trail=10)[1:] == (100, 1, "data_end")
    # Shorts trail the other way.
    o, h, l, c = bars((100, 100, 100, 100), (100, 101, 80, 81), (81, 92, 80, 91))
    assert M.simulate_signal(o, h, l, c, 0, -1, 10, 50, trail=10) == (100, 90, 2, "trail")
