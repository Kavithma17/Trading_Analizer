"""All settings in one place.

The test windows, costs and pass marks were fixed BEFORE any backtest was run.
Changing them after seeing results makes those results less trustworthy.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
KLINES = DATA / "klines_4h"  # the default timeframe's candles (see klines_dir)
FUNDING = DATA / "funding"
RESULTS = ROOT / "results"

BASE_URL = "https://fapi.binance.com"
BAR_MS = 4 * 60 * 60 * 1000
DAY_MS = 24 * 60 * 60 * 1000

# ---- Candle timeframes the dashboard can scan ----
# The backtest, its approval and paper trading use ONLY the default (4h). Scans on the
# others use the same rules, counted in candles of that timeframe, but are never approved.
TIMEFRAMES = {"15m": 15 * 60 * 1000, "1h": 60 * 60 * 1000, "4h": BAR_MS, "1d": DAY_MS}
DEFAULT_TIMEFRAME = "4h"
LIVE_HISTORY_DAYS = 260  # the other timeframes download only this much history (the rules need 200 days)


def klines_dir(timeframe=DEFAULT_TIMEFRAME):
    return DATA / f"klines_{timeframe}"

# ---- Test windows (UTC) ----
HISTORY_START = "2021-01-01"
DEV_START = "2022-01-01"      # first training window starts here
HOLDOUT_START = "2026-05-01"  # final period: used only if walk-forward passes
HOLDOUT_END = "2026-11-01"
TRAIN_MONTHS = 12
TEST_MONTHS = 3

# ---- Which coins are allowed (checked using only past data) ----
MIN_HISTORY_DAYS = 200
MIN_MEDIAN_VOLUME = 20_000_000  # 30-day median daily volume, in USDT

# ---- Extra live-only checks: these can only REMOVE coins ----
LIVE_MIN_24H_VOLUME = 10_000_000
LIVE_MAX_SPREAD_BPS = 8.0
LIVE_MAX_SIGNAL_AGE_MIN = 30
LIVE_MAX_DRIFT_ATR = 0.25

# ---- Strategy: fixed rules, the same for every coin ----
EMA_FAST_D = 20
EMA_SLOW_D = 50
ATR_BARS = 14
VOLUME_BARS = 30
MIN_VOLUME_RATIO = 1.2
MIN_ATR_PCT = 0.004
MAX_ATR_PCT = 0.06
MAX_STOP_PCT = 0.15             # far from liquidation at 2x isolated margin
MAX_DAILY_FUNDING_COST = 0.0015 # skip if the last 24h cost this side more
MAX_HOLD_MS = 7 * DAY_MS        # close a trade after 7 days
MAX_HOLD_BARS = MAX_HOLD_MS // BAR_MS  # 42 candles on 4h

RSI_BARS = 14
BAND_BARS = 20
MAX_RANGE_GAP = 0.03            # range strategy: daily EMAs must be within 3%

# Version 2 of the rules, decided on 2026-12-13 BEFORE testing them. Three changes, all
# standard trend-following practice rather than fitted to the old results:
#  1. Every trade must follow BTC's daily trend (see strategy.features and strategy.signals).
#  2. Breakout only. Switching between three strategies each quarter mostly chased noise.
#  3. A trailing stop ("trail") follows the price by the starting stop distance, so winners
#     can keep running. The target becomes a far-away cap at 5x the stop distance.
# Only one group of settings is used at a time, chosen from past data.
# Small on purpose: more combinations make lucky results more likely.
# The pullback and reversion rules are kept in strategy.py but aren't in the grid.
PARAM_GRID = [
    {"kind": "breakout", "breakout": b, "stop_atr": s, "target_r": 5.0, "trail": True}
    for b in (20, 55) for s in (2.0, 3.0)
]

# ---- Loss protections: the same in the backtest and paper trading ----
COOLDOWN_MS = DAY_MS            # wait 1 day before trading the same coin again
STOP_GUARD_COUNT = 3            # after 3 stop-losses...
STOP_GUARD_WINDOW_MS = 7 * DAY_MS   # ...within 7 days...
STOP_GUARD_PAUSE_MS = 2 * DAY_MS    # ...pause all new trades for 2 days
DRAWDOWN_LIMIT = 0.04           # after a 4% account drop...
DRAWDOWN_WINDOW_MS = 30 * DAY_MS    # ...from trades closed within 30 days...
DRAWDOWN_PAUSE_MS = 7 * DAY_MS      # ...pause all new trades for 7 days

# ---- Ranking: weights add up to 1 ----
W_STRENGTH, W_HISTORY, W_COST = 0.5, 0.3, 0.2
HISTORY_SHRINK_TRADES = 30  # pulls coins with few past trades towards zero
MAX_CORRELATION = 0.85
SHORTLIST = 3

# ---- Costs per side, as a fraction of position value ----
FEE = 0.0005
SLIPPAGE = 0.0005
STRESS_MULTIPLIER = 2.0

# ---- Paper account risk ----
START_EQUITY = 10_000.0
RISK_PER_TRADE = 0.005
MAX_LEVERAGE = 2.0

# ---- Pass marks ----
GATES = {
    "min_trades": 100,
    "min_profit_factor": 1.15,
    "max_drawdown": 0.20,
    "min_positive_folds": 0.55,
    "holdout_min_trades": 15,
}
