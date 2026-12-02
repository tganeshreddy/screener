"""Vectorised indicator maths. Everything works on wide (date x symbol) frames,
so one expression covers the whole universe.

Conventions
  * "prior" windows exclude today (breakouts compare today with yesterday's N-day high)
  * vol_avg_N includes today; vol_ratio_N = today's volume / avg of the *previous* N days
  * RSI / ATR use Wilder smoothing (ewm alpha=1/n). Seeds differ slightly from
    TradingView for the first ~100 bars, then converge.
"""
import numpy as np
import pandas as pd

from core import config
from .rs import rs_line, rs_raw, rs_rating


# ---------------------------------------------------------------- helpers
def sma(df, n):
    return df.rolling(n, min_periods=n).mean()


def ema(df, n):
    return df.ewm(span=n, adjust=False, min_periods=n).mean()


def wilder(df, n):
    return df.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def rsi(close, n=14):
    d = close.diff()
    up, dn = wilder(d.clip(lower=0), n), wilder((-d).clip(lower=0), n)
    out = 100 - 100 / (1 + up / dn)
    return out.where(dn != 0, 100.0).where(up.notna())


def true_range(h, l, c):
    pc = c.shift(1)
    tr = np.maximum(np.maximum(h - l, (h - pc).abs()), (l - pc).abs())
    return pd.DataFrame(tr, index=c.index, columns=c.columns)


def streak(cond: pd.DataFrame) -> pd.DataFrame:
    """Consecutive True count ending today (0 when today is False)."""
    r = cond.astype(int)
    cs = r.cumsum()
    reset = cs.where(r == 0).ffill().fillna(0)
    return cs - reset


def bridge_gaps(panels: dict, limit: int) -> dict:
    """Fill short holes (trading halts) with flat zero-volume bars so rolling
    windows don't go NaN for weeks afterwards. Leading NaNs (pre-listing) stay."""
    c = panels["close"]
    filled = c.isna() & c.ffill(limit=limit).notna()
    c2 = c.ffill(limit=limit)
    out = dict(panels)
    out["close"] = c2
    for f in ("open", "high", "low"):
        out[f] = panels[f].where(~filled, c2)
    out["volume"] = panels["volume"].where(~filled, 0.0)
    out["turnover"] = panels["turnover"].where(~filled, 0.0)
    return out


# ---------------------------------------------------------------- daily
def compute_daily(p: dict, index_close=None) -> dict:
    o, h, l, c, v, t = (p[k] for k in ("open", "high", "low", "close", "volume", "turnover"))
    f = {k: p[k] for k in ("open", "high", "low", "close", "volume", "turnover", "deliv_pct")}

    pc = c.shift(1)
    rng = h - l
    f["bars"] = c.notna().cumsum().where(c.notna())
    f["chg_1d"] = (c / pc - 1) * 100
    f["gap_pct"] = (o / pc - 1) * 100
    f["close_in_range"] = ((c - l) / rng.where(rng > 0)).fillna(0.5).where(c.notna())

    # volatility
    atr = wilder(true_range(h, l, c), 14)
    f["atr_14"] = atr
    f["atr_pct"] = atr / c * 100
    f["adr_pct_20"] = ((h / l).rolling(20, min_periods=20).mean() - 1) * 100
    f["range_atr"] = rng / atr
    f["nr4"] = (rng <= rng.rolling(4, min_periods=4).min()).astype(int)
    f["nr7"] = (rng <= rng.rolling(7, min_periods=7).min()).astype(int)
    f["inside_day"] = ((h <= h.shift(1)) & (l >= l.shift(1))).astype(int)

    # trend
    for n in (10, 20, 50, 150, 200):
        f[f"sma_{n}"] = sma(c, n)
    f["ema_10"], f["ema_20"] = ema(c, 10), ema(c, 20)
    f["sma200_up_days"] = streak(f["sma_200"] > f["sma_200"].shift(1))

    # volume
    f["vol_avg_20"], f["vol_avg_50"] = sma(v, 20), sma(v, 50)
    f["vol_ratio_20"] = v / f["vol_avg_20"].shift(1)
    f["vol_ratio_1d"] = v / v.shift(1).where(v.shift(1) > 0)
    f["turnover_avg_20"] = sma(t, 20)

    # highs / lows / breakouts (prior-window highs exclude today)
    f["high_52w"] = h.rolling(252, min_periods=60).max()
    f["low_52w"] = l.rolling(252, min_periods=60).min()
    f["pct_from_high_52w"] = (c / f["high_52w"] - 1) * 100
    f["pct_from_low_52w"] = (c / f["low_52w"] - 1) * 100
    for name, n in (("brk_20", 20), ("brk_50", 50), ("brk_52w", 252)):
        prior = h.rolling(n, min_periods=min(n, 60)).max().shift(1)
        f[name] = (c > prior).astype(int)

    # returns (percent)
    for name, n in (("ret_5d", 5), ("ret_21d", 21), ("ret_63d", 63),
                    ("ret_126d", 126), ("ret_252d", 252)):
        f[name] = c.pct_change(n, fill_method=None) * 100

    # extension from moving averages, in ATRs
    f["dist_ema10_atr"] = (c - f["ema_10"]) / atr
    f["dist_ema20_atr"] = (c - f["ema_20"]) / atr
    f["dist_sma50_atr"] = (c - f["sma_50"]) / atr

    # momentum
    f["rsi_14"] = rsi(c, 14)
    macd = ema(c, 12) - ema(c, 26)
    sig = macd.ewm(span=9, adjust=False, min_periods=9).mean()
    f["macd"], f["macd_signal"], f["macd_hist"] = macd, sig, macd - sig

    # relative strength
    raw = rs_raw(c)
    f["rs_raw"] = raw
    f["rs_rating"] = rs_rating(raw)
    f["rs_line"], f["rs_line_high"] = rs_line(c, index_close)

    # Minervini trend template (technical criteria only)
    f["tt_pass"] = (
        (c > f["sma_150"]) & (c > f["sma_200"]) & (f["sma_150"] > f["sma_200"])
        & (f["sma200_up_days"] >= config.TT_SMA200_UP_DAYS)
        & (f["sma_50"] > f["sma_150"]) & (f["sma_50"] > f["sma_200"])
        & (c > f["sma_50"])
        & (f["pct_from_low_52w"] >= config.TT_MIN_ABOVE_LOW)
        & (f["pct_from_high_52w"] >= -config.TT_MAX_BELOW_HIGH)
        & (f["rs_rating"] >= config.TT_MIN_RS)
    ).astype(int)
    return f


# ---------------------------------------------------------- weekly / monthly
WEEKLY = dict(sma=[10, 30, 40], ema=[10], vol_n=10,
              rets={"ret_4w": 4, "ret_13w": 13, "ret_26w": 26, "ret_52w": 52},
              high=("high_52w", "pct_from_high_52w", 52), brk=("brk_10w", 10))
MONTHLY = dict(sma=[5, 10], ema=[], vol_n=6,
               rets={"ret_3m": 3, "ret_6m": 6, "ret_12m": 12},
               high=("high_12m", "pct_from_high_12m", 12), brk=("brk_12m", 12))


def compute_tf(p: dict, spec: dict) -> dict:
    o, h, l, c, v = (p[k] for k in ("open", "high", "low", "close", "volume"))
    f = {k: p[k] for k in ("open", "high", "low", "close", "volume")}
    for n in spec["sma"]:
        f[f"sma_{n}"] = sma(c, n)
    for n in spec["ema"]:
        f[f"ema_{n}"] = ema(c, n)
    atr = wilder(true_range(h, l, c), 14)
    f["atr_14"], f["rsi_14"] = atr, rsi(c, 14)
    for name, n in spec["rets"].items():
        f[name] = c.pct_change(n, fill_method=None) * 100
    hi_name, pct_name, hi_n = spec["high"]
    f[hi_name] = h.rolling(hi_n, min_periods=max(4, hi_n // 2)).max()
    f[pct_name] = (c / f[hi_name] - 1) * 100
    brk_name, brk_n = spec["brk"]
    prior = h.rolling(brk_n, min_periods=brk_n).max().shift(1)
    f[brk_name] = (c > prior).astype(int)
    n = spec["vol_n"]
    f[f"vol_ratio_{n}"] = v / sma(v, n).shift(1)
    return f
