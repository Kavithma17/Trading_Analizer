"""Trading rules. The backtest and the live scanner both use THIS code.

Every value on a row uses only data known when that candle closed (4h unless bar_ms says otherwise).
"""
import numpy as np
import pandas as pd

from . import config as C


def trim_dead(df):
    """Remove the flat zero-volume candles Binance adds after a coin is delisted."""
    traded = np.flatnonzero(df.quote_volume.to_numpy() > 0)
    return df.iloc[: traded[-1] + 1] if len(traded) else df.iloc[:0]


def to_grid(df, bar_ms=C.BAR_MS):
    """Put candles on a full grid of bar_ms candles. Missing candles become NaN, never made-up prices."""
    if df.empty:
        return df
    grid = pd.RangeIndex(int(df.index[0]), int(df.index[-1]) + bar_ms, bar_ms)
    out = df.reindex(grid)
    out.index.name = "open_time"
    return out


def daily_features(df, bar_ms=C.BAR_MS):
    """Features from COMPLETE UTC days, indexed by when each day finished."""
    valid = df.dropna(subset=["close"])
    g = valid.groupby(valid.index // C.DAY_MS)
    d = pd.DataFrame({"close": g.close.last(), "volume": g.quote_volume.sum(), "bars": g.close.count()})
    d = d[d.bars == C.DAY_MS // bar_ms]
    out = pd.DataFrame(index=d.index)
    out["d_close"] = d.close
    out["ema_fast"] = d.close.ewm(span=C.EMA_FAST_D, adjust=False).mean()
    out["ema_slow"] = d.close.ewm(span=C.EMA_SLOW_D, adjust=False).mean()
    out["median_volume"] = d.volume.rolling(30).median()
    out["days"] = np.arange(1, len(d) + 1)
    out.index = (out.index + 1) * C.DAY_MS  # a day is known only once it has ended
    return out


def features(df, funding, bar_ms=C.BAR_MS, market=None):
    """df must already be trimmed and on the full grid of bar_ms candles.

    market: daily_features of BTC, for the BTC trend filter. Without it there are no signals.
    """
    f = df.copy()
    f["close_time"] = f.index + bar_ms
    prev = f.close.shift(1)
    tr = pd.concat([f.high - f.low, (f.high - prev).abs(), (f.low - prev).abs()], axis=1).max(axis=1, skipna=False)
    f["atr"] = tr.rolling(C.ATR_BARS).mean()
    f["volume_ratio"] = f.quote_volume / f.quote_volume.shift(1).rolling(C.VOLUME_BARS).mean()

    # RSI with simple averages, so it doesn't depend on where the data starts.
    change = f.close.diff()
    gain = change.clip(lower=0).rolling(C.RSI_BARS).mean()
    loss = (-change).clip(lower=0).rolling(C.RSI_BARS).mean()
    f["rsi"] = 100 * gain / (gain + loss).where(lambda x: x > 0)
    f["bb_mid"] = f.close.rolling(C.BAND_BARS).mean()
    f["bb_std"] = f.close.rolling(C.BAND_BARS).std(ddof=0)

    # Latest complete day. If it's more than a day old, leave it blank (no signal).
    d = daily_features(df, bar_ms)
    pos = np.searchsorted(d.index.to_numpy(), f.close_time.to_numpy(), side="right") - 1
    for col in d.columns:
        f[col] = np.where(pos >= 0, d[col].to_numpy()[np.maximum(pos, 0)], np.nan) if len(d) else np.nan
    if len(d):
        age = f.close_time.to_numpy() - d.index.to_numpy()[np.maximum(pos, 0)]
        f.loc[(pos < 0) | (age >= C.DAY_MS), list(d.columns)] = np.nan

    f["btc_trend"] = btc_trend(market, f.close_time.to_numpy())

    # Funding paid by longs over the last 24h. No funding data means no signal.
    t = funding.index.to_numpy()
    cum = np.concatenate([[0.0], np.cumsum(funding.to_numpy())])
    ct = f.close_time.to_numpy()
    hi, lo = np.searchsorted(t, ct, side="right"), np.searchsorted(t, ct - C.DAY_MS, side="right")
    f["funding_24h"] = np.where(hi > lo, cum[hi] - cum[lo], np.nan)
    return f


def btc_trend(market, close_time):
    """BTC's daily trend known at each close time: 1 up, -1 down, 0 neither, NaN unknown.

    It uses the same definition as each coin's own daily trend, and only complete days.
    """
    out = np.full(len(close_time), np.nan)
    if market is None or not len(market):
        return out
    idx = market.index.to_numpy()
    pos = np.searchsorted(idx, close_time, side="right") - 1
    m = market.iloc[np.maximum(pos, 0)]
    up = ((m.d_close > m.ema_slow) & (m.ema_fast > m.ema_slow)).to_numpy()
    down = ((m.d_close < m.ema_slow) & (m.ema_fast < m.ema_slow)).to_numpy()
    known = (pos >= 0) & (close_time - idx[np.maximum(pos, 0)] < C.DAY_MS)
    return np.where(known, np.where(up, 1.0, np.where(down, -1.0, 0.0)), np.nan)


def signals(f, params):
    """Return the rows with a valid setup. side: +1 = LONG, -1 = SHORT."""
    atr_pct = f.atr / f.close
    stop_pct = params["stop_atr"] * atr_pct
    up = (f.d_close > f.ema_slow) & (f.ema_fast > f.ema_slow)
    down = (f.d_close < f.ema_slow) & (f.ema_fast < f.ema_slow)
    gap = (f.ema_fast - f.ema_slow).abs() / f.ema_slow
    prev = f.close.shift(1)
    common = ((f.days >= C.MIN_HISTORY_DAYS) & (f.median_volume >= C.MIN_MEDIAN_VOLUME)
              & f.volume_ratio.notna()
              & atr_pct.between(C.MIN_ATR_PCT, C.MAX_ATR_PCT) & (stop_pct <= C.MAX_STOP_PCT))

    # Each strategy sets its entries, how strong each one is (edge), and how well
    # the daily trend fits (context).
    kind = params["kind"]
    if kind == "breakout":  # closes past its recent high/low with the trend, on strong volume
        n = params["breakout"]
        top, bottom = f.high.shift(1).rolling(n).max(), f.low.shift(1).rolling(n).min()
        common &= f.volume_ratio >= C.MIN_VOLUME_RATIO
        long, short = up & (f.close > top), down & (f.close < bottom)
        long_edge, short_edge = (f.close - top) / f.atr, (bottom - f.close) / f.atr
        context = gap / 0.10
    elif kind == "pullback":  # RSI recovers after a dip in an uptrend (opposite for shorts)
        low, high = params["rsi"], 100 - params["rsi"]
        prev_rsi = f.rsi.shift(1)
        long = up & (prev_rsi < low) & (f.rsi >= low)
        short = down & (prev_rsi > high) & (f.rsi <= high)
        long_edge, short_edge = (f.rsi - low) / 15, (high - f.rsi) / 15
        context = gap / 0.10
    elif kind == "reversion":  # closes back inside the Bollinger Bands with no strong trend
        lower = f.bb_mid - params["band"] * f.bb_std
        upper = f.bb_mid + params["band"] * f.bb_std
        flat = gap < C.MAX_RANGE_GAP
        long = flat & (prev < lower.shift(1)) & (f.close >= lower)
        short = flat & (prev > upper.shift(1)) & (f.close <= upper)
        long_edge, short_edge = (f.close - lower) / f.atr, (upper - f.close) / f.atr
        context = 1 - gap / C.MAX_RANGE_GAP
    else:
        raise ValueError(f"Unknown strategy: {kind}")

    # Every strategy must follow BTC's daily trend: most coins move with BTC.
    long &= common & (f.funding_24h <= C.MAX_DAILY_FUNDING_COST) & (f.btc_trend == 1)
    short &= common & (-f.funding_24h <= C.MAX_DAILY_FUNDING_COST) & (f.btc_trend == -1)

    side = pd.Series(np.where(long, 1, np.where(short, -1, 0)), index=f.index)
    hit = side != 0
    s = f.loc[hit, ["close_time", "close", "atr", "volume_ratio", "funding_24h", "median_volume"]].copy()
    s["side"] = side[hit]
    s["stop_dist"] = params["stop_atr"] * s.atr
    s["target_dist"] = params["target_r"] * s.stop_dist
    s["cost_r"] = round_trip_cost() / (s.stop_dist / s.close + round_trip_cost())

    edge = long_edge[hit].where(s.side > 0, short_edge[hit]).clip(0, 1)
    volume = ((s.volume_ratio - C.MIN_VOLUME_RATIO) / 2).clip(0, 1)
    s["strength"] = (edge + volume + context[hit].clip(0, 1)) / 3
    return s


def round_trip_cost(cost_mult=1.0):
    return 2 * (C.FEE + C.SLIPPAGE) * cost_mult


def history_score(past_r):
    """Average past result in R, pulled towards zero when there are few trades."""
    return float(np.sum(past_r)) / (len(past_r) + C.HISTORY_SHRINK_TRADES)


def score(strength, hist_r, cost_r):
    """Ranking score from 0 to 100. This is NOT a win probability."""
    hist = np.clip(hist_r + 0.5, 0, 1)
    cost = 1 - np.clip(cost_r / 0.2, 0, 1)
    return 100 * (C.W_STRENGTH * strength + C.W_HISTORY * hist + C.W_COST * cost)


def position(equity, entry, stop, cost_mult=1.0):
    """Position value where a stop-out, including costs, loses about 0.5%.

    Position value is limited to 2x equity.
    """
    loss_frac = abs(entry - stop) / entry + round_trip_cost(cost_mult)
    return min(equity * C.RISK_PER_TRADE / loss_frac, equity * C.MAX_LEVERAGE)
