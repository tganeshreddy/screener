"""'Surfing' / persistence counters (consecutive days).

  days_above_ema10, days_above_ema20, days_above_sma50   close above the average
  higher_low_streak                                      low above prior day's low
"""
import pandas as pd

NEEDS = ["low", "close", "ema_10", "ema_20", "sma_50"]


def _streak(cond: pd.DataFrame) -> pd.DataFrame:
    r = cond.astype(int)
    cs = r.cumsum()
    return cs - cs.where(r == 0).ffill().fillna(0)


def compute(w: dict) -> dict:
    c, l = w["close"], w["low"]
    return {
        "days_above_ema10": _streak(c > w["ema_10"]),
        "days_above_ema20": _streak(c > w["ema_20"]),
        "days_above_sma50": _streak(c > w["sma_50"]),
        "higher_low_streak": _streak(l > l.shift(1)),
    }
