"""Trade simulation, with careful assumptions about fills and costs."""
import numpy as np
import pandas as pd

from . import config as C
from . import protections as P
from . import strategy as S


def simulate_signal(o, h, l, c, i, side, stop_dist, target_dist, hold_bars=C.MAX_HOLD_BARS, trail=None):
    """Simulate one signal from candle i, entering at the NEXT candle's open.

    Returns (entry, exit price, exit candle, reason), or None if it can't be completed.
    - If a candle touches both the stop and target, the STOP counts first.
    - If price opens past the stop, exit at that worse open price.
    - If price opens past the target, still use only the target price.
    - trail: after each candle CLOSES, move the stop to this distance from the best price
      so far (never backwards). A candle is always checked against the stop from before it.
      An exit at a profit from the moved stop is called "trail".
    """
    n, e = len(o), i + 1
    if e >= n or not np.isfinite(o[e]):
        return None
    entry = o[e]
    stop, target = entry - side * stop_dist, entry + side * target_dist
    if min(stop, target) <= 0:
        return None
    last, best = e + hold_bars - 1, entry

    def stopped(price, reason):
        return "trail" if side * (price - entry) > 0 else reason
    for j in range(e, min(last, n - 1) + 1):
        if not np.isfinite(o[j]):
            continue  # missing candle: the next real open can still gap past the stop
        if side * (o[j] - stop) <= 0:
            return entry, o[j], j, stopped(o[j], "stop_gap")
        if (l[j] <= stop) if side > 0 else (h[j] >= stop):
            return entry, stop, j, stopped(stop, "stop")
        if (h[j] >= target) if side > 0 else (l[j] <= target):
            return entry, target, j, "target"
        if trail:
            best = max(best, h[j]) if side > 0 else min(best, l[j])
            stop = max(stop, best - trail) if side > 0 else min(stop, best + trail)
    if last < n:
        j = last
        while not np.isfinite(c[j]):  # last candle missing: use the next real one
            j += 1
            if j >= n:
                return None
        return entry, c[j], j, "time"
    return entry, c[n - 1], n - 1, "data_end"


def build_events(symbol, f, funding, params, data_end, cost_mult=1.0, bar_ms=C.BAR_MS):
    """Simulate every signal for one coin. Results are in R (1 = the planned loss)."""
    sig = S.signals(f, params)
    o, h, l, c = (f[x].to_numpy() for x in ("open", "high", "low", "close"))
    t0 = int(f.index[0]) if len(f) else 0
    ft = funding.index.to_numpy()
    cum = np.concatenate([[0.0], np.cumsum(funding.to_numpy())])
    still_trading = len(f) > 0 and int(f.index[-1]) + bar_ms >= data_end
    rows = []
    for t, s in zip(sig.index, sig.itertuples(index=False)):
        res = simulate_signal(o, h, l, c, (int(t) - t0) // bar_ms, s.side, s.stop_dist, s.target_dist,
                              C.MAX_HOLD_MS // bar_ms, s.stop_dist if params.get("trail") else None)
        if res is None or (res[3] == "data_end" and still_trading):
            continue  # the result isn't known yet
        entry, exit_, j, reason = res
        entry_time, exit_time = int(t) + bar_ms, t0 + (j + 1) * bar_ms
        paid = cum[np.searchsorted(ft, exit_time, "right")] - cum[np.searchsorted(ft, entry_time, "right")]
        # Count funding costs in full, but don't count funding income.
        funding_cost = max(s.side * paid, 0.0) * cost_mult
        net = s.side * (exit_ / entry - 1) - S.round_trip_cost(cost_mult) - funding_cost
        loss_frac = s.stop_dist / entry + S.round_trip_cost(cost_mult)
        rows.append((symbol, entry_time, exit_time, s.side, net / loss_frac, loss_frac,
                     s.strength, s.cost_r, reason))
    return pd.DataFrame(rows, columns=["symbol", "entry_time", "exit_time", "side", "r", "loss_frac",
                                       "strength", "cost_r", "reason"])


def add_scores(events):
    """Score each event using only that coin's non-overlapping trades that had already closed."""
    if events.empty:
        return events.assign(hist_r=pd.Series(dtype=float), score=pd.Series(dtype=float))
    parts = []
    for _, g in events.sort_values("entry_time").groupby("symbol", sort=True):
        g = g.copy()
        hist, closed, pending, busy_until = [], [], None, -1
        for e in g.itertuples():
            if pending is not None and pending[0] <= e.entry_time:
                closed.append(pending[1])
                pending = None
            hist.append(S.history_score(closed))
            if e.entry_time >= busy_until:
                pending, busy_until = (e.exit_time, e.r), e.exit_time
        g["hist_r"] = hist
        parts.append(g)
    out = pd.concat(parts)
    out["score"] = S.score(out.strength, out.hist_r, out.cost_r)
    return out.sort_values(["entry_time", "score", "symbol"], ascending=[True, False, True]).reset_index(drop=True)


def portfolio(events, start, end, history=None, rng=None):
    """Take the best-scored signal, one trade at a time, using the loss protections.

    history holds earlier closed trades, and new trades are added to it. That carries
    open trades, cooldowns and pauses into the next test period.
    With rng, choose randomly from the same signals instead (used for comparison).
    """
    history = [] if history is None else history
    ev = events[(events.entry_time >= start) & (events.entry_time < end)]
    if rng is not None:
        ev = ev.assign(_k=rng.random(len(ev))).sort_values(["entry_time", "_k"])
    blocked = max(history[-1]["exit_time"], P.pause_until(history)) if history else 0
    cooldown = P.cooldowns(history)
    picks = []
    for idx, et, xt, sym, reason, ret in zip(ev.index, ev.entry_time, ev.exit_time, ev.symbol,
                                             ev.reason, account_returns(ev)):
        if et < blocked or et < cooldown.get(sym, 0):
            continue
        picks.append(idx)
        history.append({"symbol": sym, "exit_time": xt, "reason": reason, "account_return": ret})
        blocked = max(xt, P.pause_until(history))
        cooldown[sym] = xt + C.COOLDOWN_MS
    return ev.loc[picks].drop(columns="_k", errors="ignore")


def account_returns(trades):
    """Change in account value per trade, after the 2x position limit."""
    size = np.minimum(C.RISK_PER_TRADE / trades.loss_frac, C.MAX_LEVERAGE)
    return (trades.r * trades.loss_frac * size).to_numpy()


def metrics(trades):
    if trades.empty:
        return {"trades": 0, "avg_r": 0.0, "win_rate": 0.0, "profit_factor": 0.0, "return": 0.0, "max_drawdown": 0.0}
    r = trades.r.to_numpy()
    eq = np.concatenate([[1.0], np.cumprod(1 + account_returns(trades))])
    losses = -r[r < 0].sum()
    return {
        "trades": len(r),
        "avg_r": float(r.mean()),
        "win_rate": float((r > 0).mean()),
        "profit_factor": float(r[r > 0].sum() / losses) if losses > 0 else 99.0,
        "return": float(eq[-1] - 1),
        # Measured when trades close, so drops during a trade aren't included.
        "max_drawdown": float((1 - eq / np.maximum.accumulate(eq)).max()),
    }
