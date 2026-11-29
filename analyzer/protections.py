"""Loss protections. The backtest and paper trading both use THIS code.

history: closed trades, oldest first. Each one needs symbol, exit_time, reason and
account_return. Only one trade is open at a time, so no trades can open during a pause.
That means only a pause started by the LATEST closed trade can still be active.
"""
from . import config as C

STOPS = ("stop", "stop_gap")


def pause_until(history):
    """Time (ms) when new trades are allowed again. 0 means there's no pause."""
    if not history:
        return 0
    last = history[-1]["exit_time"]
    stops, returns = 0, []
    for t in reversed(history):
        age = last - t["exit_time"]
        if age >= max(C.STOP_GUARD_WINDOW_MS, C.DRAWDOWN_WINDOW_MS):
            break
        if age < C.STOP_GUARD_WINDOW_MS and t["reason"] in STOPS:
            stops += 1
        if age < C.DRAWDOWN_WINDOW_MS:
            returns.append(t["account_return"])

    until = 0
    if stops >= C.STOP_GUARD_COUNT:
        until = last + C.STOP_GUARD_PAUSE_MS
    equity = peak = 1.0
    for r in reversed(returns):  # back to oldest first
        equity *= 1 + r
        peak = max(peak, equity)
    if 1 - equity / peak >= C.DRAWDOWN_LIMIT:
        until = max(until, last + C.DRAWDOWN_PAUSE_MS)
    return until


def cooldowns(history):
    """Time (ms) when each coin can be traded again."""
    return {t["symbol"]: t["exit_time"] + C.COOLDOWN_MS for t in history}
