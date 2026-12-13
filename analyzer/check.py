"""Check real data for two common backtest mistakes, for all strategies.

python -m analyzer.check
1. Future data: cut off later candles, recalculate, and check past signals don't change.
2. Indicator history: start the data later and check the daily EMAs still match.
It doesn't calculate profit and only uses data from before the holdout period.
"""
import numpy as np
import pandas as pd

from . import config as C
from . import strategy as S
from .backtest import load_market, load_universe
from .data import ms

COINS = 12
CUTS = 8
MAX_EMA_DIFF = 0.005  # 0.5%


def cut_matches(f, fund, cut, market):
    """Do the features and signals stay the same when later data is removed?"""
    raw = f[["open", "high", "low", "close", "quote_volume"]].iloc[:cut]
    end = int(raw.index[-1]) + C.BAR_MS
    part = S.features(raw, fund[fund.index <= end], market=market)
    try:
        pd.testing.assert_frame_equal(part, f.iloc[:cut], check_freq=False)
        for p in C.PARAM_GRID:
            pd.testing.assert_frame_equal(S.signals(part, p), S.signals(f, p).loc[:raw.index[-1]],
                                          check_freq=False)
    except AssertionError:
        return False
    return True


def ema_difference(f, fund, market):
    """Biggest EMA difference when the data starts one year later, after the warm-up."""
    skip = 365 * 6
    if len(f) < skip + (C.MIN_HISTORY_DAYS + 30) * 6:
        return None
    late = S.features(f[["open", "high", "low", "close", "quote_volume"]].iloc[skip:], fund, market=market)
    late = late[late.days >= C.MIN_HISTORY_DAYS]
    cols = ["ema_fast", "ema_slow"]
    diff = (late[cols] / f.loc[late.index, cols] - 1).abs().max().max()
    return float(diff) if np.isfinite(diff) else None


def main():
    coins, _, _ = load_universe(ms(C.HOLDOUT_START))
    market = load_market(ms(C.HOLDOUT_START))
    rng = np.random.default_rng(11)
    usable = sorted(s for s, (f, _) in coins.items() if len(f) > C.MIN_HISTORY_DAYS * 6 + 500)
    names = ["BTCUSDT"] + [str(x) for x in rng.choice([s for s in usable if s != "BTCUSDT"],
                                                       min(COINS, len(usable)) - 1, replace=False)]
    bad, diffs, cuts = [], {}, 0
    for sym in names:
        f, fund = coins[sym]
        # Include candles that gave a signal: future data is most likely to show up there.
        hits = [f.index.get_loc(t) + 1 for p in C.PARAM_GRID for t in S.signals(f, p).index[-1:]]
        for cut in set(hits) | set(int(x) for x in rng.integers(C.MIN_HISTORY_DAYS * 6, len(f), CUTS)):
            cuts += 1
            if not cut_matches(f, fund, cut, market):
                bad.append((sym, cut))
        d = ema_difference(f, fund, market)
        if d is not None:
            diffs[sym] = d
    worst = max(diffs.values()) if diffs else None
    print(f"Future data: {len(names)} coins, {cuts} cut-off points, "
          f"{len(C.PARAM_GRID)} groups of settings, problems: {len(bad)} {bad[:5]}")
    print(f"Indicator history: {len(diffs)} coins, biggest EMA difference: "
          f"{'not enough data' if worst is None else f'{worst:.4%}'} (limit {MAX_EMA_DIFF:.1%})")
    if bad or worst is None or worst > MAX_EMA_DIFF:
        raise SystemExit("CHECK FAILED: don't run the backtest until this is fixed")
    print("CHECK PASSED")


if __name__ == "__main__":
    main()
