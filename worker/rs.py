"""Relative-strength: IBD-style rating (cross-sectional) and RS line vs index."""
import numpy as np
import pandas as pd

# (lookback in trading days, weight) - most recent quarter counts double
RS_PERIODS = [(63, 0.4), (126, 0.2), (189, 0.2), (252, 0.2)]
RS_MIN_BARS = 126  # need at least 6 months; weights renormalise for young stocks


def rs_raw(close: pd.DataFrame) -> pd.DataFrame:
    num = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    den = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    for n, w in RS_PERIODS:
        r = close.pct_change(n, fill_method=None)
        ok = r.notna()
        num += r.fillna(0.0) * w
        den += ok * w
    raw = (num / den.where(den > 0)) * 100
    bars = close.notna().cumsum()
    return raw.where(bars >= RS_MIN_BARS)


def rs_rating(raw: pd.DataFrame) -> pd.DataFrame:
    """Percentile rank 1..99 across the stored universe, per day."""
    pct = raw.rank(axis=1, pct=True)
    return (pct * 98 + 1).round()


def rs_line(close: pd.DataFrame, index_close):
    """Stock / benchmark ratio (x100) and a flag for a new 52-week RS-line high."""
    if index_close is None:
        nan = pd.DataFrame(np.nan, index=close.index, columns=close.columns)
        return nan, nan.copy()
    idx = index_close.reindex(close.index).ffill()
    line = close.div(idx, axis=0) * 100
    prior_high = line.rolling(252, min_periods=60).max().shift(1)
    new_high = (line > prior_high).astype(float).where(line.notna() & prior_high.notna())
    return line, new_high
