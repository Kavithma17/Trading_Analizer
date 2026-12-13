"""Walk-forward test, plus a one-time final holdout test.

python -m analyzer.backtest
Saves the verdict and chosen settings to results/verdict.json for the live scanner.
"""
import hashlib
import json

import numpy as np
import pandas as pd

from . import config as C
from . import simulate as M
from . import strategy as S
from .binance import DataError
from .data import check_klines, load_funding, load_klines, ms, write_json

# Longest possible trade, plus a spare day. Entries stop this long before a window ends.
PURGE_MS = C.MAX_HOLD_BARS * C.BAR_MS + C.DAY_MS
VERDICT = C.RESULTS / "verdict.json"
HOLDOUT_LOG = C.RESULTS / "holdout_used.json"


def fingerprint():
    """ID for the exact rules tested. If the code changes, the old verdict is invalid."""
    h = hashlib.sha256()
    for name in ("config.py", "strategy.py", "protections.py", "simulate.py", "backtest.py"):
        text = (C.ROOT / "analyzer" / name).read_text(encoding="utf-8")
        h.update(text.replace("\r\n", "\n").encode())
    return h.hexdigest()[:16]


def load_market(end):
    """BTC's daily features from saved data before `end`, for the BTC trend filter."""
    k = check_klines(load_klines("BTCUSDT"), "BTCUSDT")
    k = S.to_grid(S.trim_dead(k[k.index + C.BAR_MS <= end]))
    if k.empty:
        raise DataError("BTCUSDT data is missing")
    return S.daily_features(k)


def load_universe(end):
    """Load saved data from BEFORE `end` only. Later data isn't used at all."""
    report = json.loads((C.DATA / "download_report.json").read_text(encoding="utf-8"))
    if report["server_time"] < end:
        raise DataError("Saved data doesn't reach the end of the test. Run: python -m analyzer.data")
    market = load_market(end)
    coins, skipped = {}, dict(report["kline_errors"])
    for sym in report["ever_liquid"]:
        if sym in report["funding_errors"]:
            skipped[sym] = "funding: " + report["funding_errors"][sym]
            continue
        k = check_klines(load_klines(sym), sym)
        k = S.to_grid(S.trim_dead(k[k.index + C.BAR_MS <= end]))
        fund = load_funding(sym)
        fund = fund[fund.index < end]
        if len(k) and len(fund):
            coins[sym] = (S.features(k, fund, market=market), fund)
    if "BTCUSDT" not in coins:
        raise DataError("BTCUSDT data is missing")
    if len(skipped) > 0.05 * report["symbols"]:
        raise DataError(f"Too many coins have data errors ({len(skipped)}). Run: python -m analyzer.data")
    return coins, skipped, report


def all_events(coins, params, end, cost_mult=1.0):
    parts = [M.build_events(s, f, fund, params, end, cost_mult) for s, (f, fund) in coins.items()]
    parts = [p for p in parts if len(p)]
    return M.add_scores(pd.concat(parts, ignore_index=True) if parts
                        else M.build_events("", next(iter(coins.values()))[0].iloc[:0],
                                            pd.Series(dtype=float), params, end))


def choose_params(events_by_param, start, end):
    """Choose the settings with the steadiest profit, using training data only.

    Returns None if no settings were profitable: that means no trades next period.
    """
    best, best_t = None, 0.0
    for k, ev in events_by_param.items():
        tr = M.portfolio(ev, start, end - PURGE_MS)
        tr = tr[tr.exit_time <= end]
        if len(tr) < 20 or tr.r.std() == 0:
            continue
        t = tr.r.mean() / tr.r.std() * np.sqrt(len(tr))
        if t > best_t:
            best, best_t = k, t
    return best


def make_folds():
    folds, test = [], pd.Timestamp(C.DEV_START) + pd.DateOffset(months=C.TRAIN_MONTHS)
    stop = pd.Timestamp(C.HOLDOUT_START)
    while test < stop:
        test_end = min(test + pd.DateOffset(months=C.TEST_MONTHS), stop)
        folds.append((ms(test - pd.DateOffset(months=C.TRAIN_MONTHS)), ms(test), ms(test_end)))
        test = test_end
    return folds


def walk_forward(events, dev_end, rng=None, chosen=None):
    """Choose on the past 12 months, trade the next 3, then move forward and repeat."""
    trades, folds, history = [], [], []
    for n, (train_start, test_start, test_end) in enumerate(make_folds()):
        k = chosen[n] if chosen is not None else choose_params(events, train_start, test_start)
        tr = None
        if k is not None:
            last_entry = min(test_end, dev_end - PURGE_MS)
            tr = M.portfolio(events[k], test_start, last_entry, history, rng)
            trades.append(tr.assign(fold=n, param=k, strategy=C.PARAM_GRID[k]["kind"]))
        folds.append({"start": str(pd.Timestamp(test_start, unit="ms").date()), "param": k,
                      "strategy": "none" if k is None else C.PARAM_GRID[k]["kind"],
                      "trades": 0 if tr is None else len(tr),
                      "sum_r": 0.0 if tr is None else float(tr.r.sum())})
    return (pd.concat(trades, ignore_index=True) if trades else pd.DataFrame()), folds


def with_stress(trades, stress_events):
    """The same trades, with higher fees, slippage and funding costs."""
    parts = []
    for k, g in trades.groupby("param"):
        st = stress_events[int(k)].set_index(["symbol", "entry_time"])
        parts.append(st.loc[list(zip(g.symbol, g.entry_time))].reset_index())
    return pd.concat(parts).sort_values("entry_time")


def bootstrap_low(r, block=10, runs=5000, seed=7):
    """Cautious estimate (5th percentile) of average R, resampling trades in blocks."""
    rng = np.random.default_rng(seed)
    n = len(r)
    starts = rng.integers(0, n, size=(runs, int(np.ceil(n / block))))
    idx = (starts[:, :, None] + np.arange(block)) % n
    return float(np.percentile(r[idx.reshape(runs, -1)[:, :n]].mean(axis=1), 5))


def buy_and_hold(f, start, end):
    c = f.close[(f.index >= start) & (f.index < end)].dropna().to_numpy()
    return {"return": float(c[-1] / c[0] - 1), "max_drawdown": float((1 - c / np.maximum.accumulate(c)).max())}


def ratio(m):
    return m["return"] / max(m["max_drawdown"], 0.01)


def main():
    C.RESULTS.mkdir(exist_ok=True)
    fp = fingerprint()
    # Until this run finishes, the scanner must not use an older verdict.
    write_json(VERDICT, {"approved": False, "fingerprint": fp, "reason": "Backtest didn't finish", "params": None})

    dev_end = ms(C.HOLDOUT_START)
    coins, skipped, report = load_universe(dev_end)
    settling = len(set(coins) & set(report["settling"]))
    print(f"Loaded {len(coins)} coins ({settling} since delisted/settling), skipped {len(skipped)}", flush=True)

    events = {}
    for k, p in enumerate(C.PARAM_GRID):
        events[k] = all_events(coins, p, dev_end)
        print(f"  settings {k + 1}/{len(C.PARAM_GRID)} {p}: {len(events[k])} signals", flush=True)
    trades, folds = walk_forward(events, dev_end)
    chosen = [f["param"] for f in folds]
    live = choose_params(events, ms(pd.Timestamp(C.HOLDOUT_START) - pd.DateOffset(months=C.TRAIN_MONTHS)), dev_end)
    m = M.metrics(trades)
    btc = buy_and_hold(coins["BTCUSDT"][0], make_folds()[0][1], dev_end)
    out = {"fingerprint": fp, "coins": len(coins), "coins_settling": settling, "skipped": skipped,
           "walk_forward": m, "folds": folds, "btc_buy_and_hold": btc}

    checks = {f"At least {C.GATES['min_trades']} trades": m["trades"] >= C.GATES["min_trades"]}
    if m["trades"]:
        stress = {k: all_events(coins, C.PARAM_GRID[k], dev_end, C.STRESS_MULTIPLIER)
                  for k in sorted({k for k in chosen if k is not None})}
        ms_ = M.metrics(with_stress(trades, stress))
        rand = [M.metrics(walk_forward(events, dev_end, np.random.default_rng(i), chosen)[0])["avg_r"]
                for i in range(200)]
        low = bootstrap_low(trades.r.to_numpy())
        no_coin = trades[trades.symbol != trades.groupby("symbol").r.sum().idxmax()]
        no_fold = trades[trades.fold != trades.groupby("fold").r.sum().idxmax()]
        positive = float(np.mean([f["sum_r"] > 0 for f in folds]))
        out.update(stress=ms_, random_pick_median_avg_r=float(np.median(rand)), bootstrap_low_avg_r=low,
                   positive_folds=positive, avg_r_without_best_coin=M.metrics(no_coin)["avg_r"],
                   avg_r_without_best_period=M.metrics(no_fold)["avg_r"],
                   by_side={n: M.metrics(trades[trades.side == v]) for n, v in (("long", 1), ("short", -1))},
                   by_strategy={n: M.metrics(g) for n, g in trades.groupby("strategy")},
                   exits={k: int(v) for k, v in trades.reason.value_counts().items()})
        checks.update({
            "Profit after costs": m["avg_r"] > 0 and m["return"] > 0,
            f"Profit factor at least {C.GATES['min_profit_factor']}": m["profit_factor"] >= C.GATES["min_profit_factor"],
            f"Drawdown at most {C.GATES['max_drawdown']:.0%}": m["max_drawdown"] <= C.GATES["max_drawdown"],
            "Profit with double costs": ms_["avg_r"] > 0,
            "Cautious (5th percentile) average R above 0": low > 0,
            f"At least {C.GATES['min_positive_folds']:.0%} of periods profitable": positive >= C.GATES["min_positive_folds"],
            "Still profitable without the best coin": M.metrics(no_coin)["avg_r"] > 0,
            "Still profitable without the best period": M.metrics(no_fold)["avg_r"] > 0,
            "Beats random choice from the same signals": m["avg_r"] > float(np.median(rand)),
            "Better return/drawdown than holding BTC": ratio(m) > ratio(btc),
            "Found usable settings for live scans": live is not None,
        })
        trades.to_csv(C.RESULTS / "walk_forward_trades.csv", index=False)
    wf_pass = all(checks.values())

    approved, reason = False, "Walk-forward test failed; the holdout data was not used"
    if wf_pass:
        used = json.loads(HOLDOUT_LOG.read_text(encoding="utf-8")) if HOLDOUT_LOG.exists() else None
        if used and used["fingerprint"] != fp:
            reason = "Holdout was already used for different rules, so it can't give a fair result"
        else:
            write_json(HOLDOUT_LOG, {"fingerprint": fp})  # log BEFORE looking at the result
            hold_end = ms(C.HOLDOUT_END)
            full, _, _ = load_universe(hold_end)
            ev = all_events(full, C.PARAM_GRID[live], hold_end)
            ht = M.portfolio(ev, dev_end, hold_end - PURGE_MS)
            h = M.metrics(ht)
            out["holdout"] = h
            checks[f"Holdout: at least {C.GATES['holdout_min_trades']} trades"] = h["trades"] >= C.GATES["holdout_min_trades"]
            checks["Holdout: profit after costs"] = h["avg_r"] > 0
            approved = all(checks.values())
            reason = "Passed every check" if approved else "Holdout test failed"

    out.update(approved=approved, reason=reason, checks={k: bool(v) for k, v in checks.items()},
               live_param_index=live, params=None if live is None else C.PARAM_GRID[live])
    write_json(VERDICT, out)

    print("\nWALK-FORWARD:", json.dumps(m))
    for key in ("stress", "by_side", "by_strategy", "exits", "random_pick_median_avg_r", "bootstrap_low_avg_r", "positive_folds",
                "avg_r_without_best_coin", "avg_r_without_best_period", "btc_buy_and_hold", "holdout"):
        if key in out:
            print(f"{key}: {json.dumps(out[key])}")
    for f in folds:
        print("  ", f)
    print()
    for name, ok in checks.items():
        print("PASS" if ok else "FAIL", "-", name)
    print("\nVERDICT:", "APPROVED FOR PAPER TRADING" if approved else "NOT APPROVED", "-", reason)


if __name__ == "__main__":
    main()
