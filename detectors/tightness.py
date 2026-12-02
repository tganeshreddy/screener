"""Range-compression measures (Qullamaggie / Stockbee style 'tight' consolidations).

  range_5d_pct, range_10d_pct   (max high - min low) / close over last 5 / 10 bars, %
  ema_spread_pct                (EMA10 - EMA20) / close, %   (small positive = coiling on rising EMAs)
  tight_close_days              consecutive days with |close-to-close| <= TIGHT_CLOSE_PCT
"""
import pandas as pd

from . import params as P

NEEDS = ["high", "low", "close", "ema_10", "ema_20"]


def _streak(cond: pd.DataFrame) -> pd.DataFrame:
    r = cond.astype(int)
    cs = r.cumsum()
    return cs - cs.where(r == 0).ffill().fillna(0)


def compute(w: dict) -> dict:
    h, l, c = w["high"], w["low"], w["close"]
    out = {}
    for n in (5, 10):
        out[f"range_{n}d_pct"] = ((h.rolling(n, min_periods=n).max()
                                   - l.rolling(n, min_periods=n).min()) / c * 100)
    out["ema_spread_pct"] = (w["ema_10"] - w["ema_20"]) / c * 100
    chg = (c / c.shift(1) - 1).abs() * 100
    out["tight_close_days"] = _streak(chg <= P.TIGHT_CLOSE_PCT)
    return out
