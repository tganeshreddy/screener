"""VCP / pivot detector (vectorised approximation, see README for caveats).

All contraction measurements use bars up to *yesterday* so that a breakout day's
own wide range cannot spoil the pattern it is breaking out of.

Outputs per symbol/day
  vcp_d1, vcp_d2, vcp_d3   depth % of oldest..newest 20-bar segment
  base_depth               depth % of the whole 60-bar base
  contractions             0-2, consecutive shrinking segments ending with the newest
  vol_dryup                avg volume of last 10 bars / avg of last 50 bars (yesterday)
  pivot_price              highest high of the newest segment
  pct_to_pivot             (pivot / close - 1) * 100; >0 below pivot, <0 above
  vcp_flag                 1 = tight base, near (below) pivot, volume drying up
  vcp_breakout             1 = same base, today closes above pivot on volume
"""
import pandas as pd

from . import params as P

NEEDS = ["high", "low", "close", "volume"]


def compute(w: dict) -> dict:
    h, l, c, v = (w[k] for k in NEEDS)
    n = P.SEG
    h1, l1, v1 = h.shift(1), l.shift(1), v.shift(1)

    hi3, lo3 = h1.rolling(n, min_periods=n).max(), l1.rolling(n, min_periods=n).min()
    hi2, lo2 = hi3.shift(n), lo3.shift(n)
    hi1, lo1 = hi3.shift(2 * n), lo3.shift(2 * n)

    d3, d2, d1 = ((hi - lo) / hi * 100 for hi, lo in ((hi3, lo3), (hi2, lo2), (hi1, lo1)))
    base_hi = pd.concat([hi1, hi2, hi3]).groupby(level=0).max()
    base_lo = pd.concat([lo1, lo2, lo3]).groupby(level=0).min()
    base_depth = (base_hi - base_lo) / base_hi * 100

    contractions = ((d3 < d2).astype(int) * (1 + (d2 < d1).astype(int))).where(d1.notna())
    vol_dryup = v1.rolling(10, min_periods=10).mean() / v1.rolling(50, min_periods=50).mean()

    pivot = hi3
    pct_to_pivot = (pivot / c - 1) * 100

    base_ok = ((contractions >= P.MIN_CONTRACTIONS) & (d3 <= P.MAX_LAST_DEPTH)
               & (base_depth <= P.MAX_BASE_DEPTH) & (vol_dryup <= P.MAX_DRYUP))
    flag = base_ok & (c <= pivot) & (pct_to_pivot <= P.NEAR_PIVOT_PCT)
    vol_ratio = v / v1.rolling(20, min_periods=20).mean()
    breakout = base_ok & (c > pivot) & (vol_ratio >= P.BREAKOUT_VOL)

    return {
        "vcp_d1": d1, "vcp_d2": d2, "vcp_d3": d3, "base_depth": base_depth,
        "contractions": contractions, "vol_dryup": vol_dryup,
        "pivot_price": pivot, "pct_to_pivot": pct_to_pivot,
        "vcp_flag": flag.astype(int), "vcp_breakout": breakout.astype(int),
    }
