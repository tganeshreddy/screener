"""Adapters that turn a data source into wide (date x symbol) panels.

Only this file knows about NSEDATA4ME's loader API, so if its signatures
differ from what the README documents, this is the one place to fix.
"""
import logging
import sys
from datetime import timedelta

import numpy as np
import pandas as pd

from core import config

log = logging.getLogger(__name__)

FIELDS = ["open", "high", "low", "close", "volume", "turnover", "deliv_pct"]
LONG_COLS = ["date", "symbol", "series", "isin", *FIELDS]


# --------------------------------------------------------------------------
# NSEDATA4ME
# --------------------------------------------------------------------------
def _import_loader():
    repo = str(config.NSE_REPO)
    if repo not in sys.path:
        sys.path.insert(0, repo)
    import loader  # noqa: WPS433  (NSEDATA4ME/loader.py)
    return loader


def _load_nsedata4me(start_date: str) -> pd.DataFrame:
    loader = _import_loader()
    kwargs = dict(symbols=None, start_date=start_date, include_delisted=False,
                  include_sme=False, adjusted=True)
    try:
        df = loader.load_data(columns=LONG_COLS, **kwargs)
    except TypeError:  # some builds may not accept `columns`
        df = loader.load_data(**kwargs)
    if "date" not in df.columns:
        df = df.reset_index()
    df.columns = [str(c).lower() for c in df.columns]
    return df


def _load_index_nsedata4me(name: str, start_date: str):
    try:
        loader = _import_loader()
        idx = loader.load_index(name)
        idx.columns = [str(c).lower() for c in idx.columns]
        if "date" in idx.columns:
            idx = idx.set_index("date")
        s = idx["close"].astype(float)
        s.index = pd.to_datetime(s.index).normalize()
        return s[s.index >= pd.Timestamp(start_date)].sort_index()
    except Exception as exc:
        log.warning("index %r unavailable (%s); RS line will be NULL", name, exc)
        return None


# --------------------------------------------------------------------------
# Synthetic data (for tests / dry runs without the 430 MB download)
# --------------------------------------------------------------------------
def _synthetic(n_symbols=150, years=7, seed=7):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(end=pd.Timestamp.today().normalize() - pd.offsets.BDay(1),
                           periods=int(252 * years))
    rows = []
    for i in range(n_symbols):
        sym = f"SYN{i:03d}"
        drift = rng.normal(0.0004, 0.0006)
        vol = rng.uniform(0.012, 0.035)
        start = rng.integers(0, 40) if i % 10 == 0 else 0       # some "IPOs"
        n = len(dates) - start
        ret = rng.normal(drift, vol, n)
        close = rng.uniform(40, 1500) * np.exp(np.cumsum(ret))
        gap = rng.normal(0, vol / 3, n)
        open_ = np.r_[close[0], close[:-1]] * (1 + gap)
        hi = np.maximum(open_, close) * (1 + rng.uniform(0, vol, n))
        lo = np.minimum(open_, close) * (1 - rng.uniform(0, vol, n))
        volume = rng.uniform(2e5, 3e6) * rng.lognormal(0, 0.4, n)
        series = "BE" if i % 37 == 5 else "EQ"
        rows.append(pd.DataFrame({
            "date": dates[start:], "symbol": sym, "series": series,
            "isin": f"INE{i:06d}", "open": open_, "high": hi, "low": lo,
            "close": close, "volume": volume.round(), "turnover": close * volume,
            "deliv_pct": rng.uniform(20, 80, n)}))
    # one "ETF" and one dead stock that stopped trading
    etf = rows[0].assign(symbol="NIFTYBEES", isin="INF000001")
    dead = rows[1].iloc[:-30].assign(symbol="DEADCO", isin="INE999999")
    df = pd.concat([*rows, etf, dead], ignore_index=True)
    idx_close = pd.Series(
        1000 * np.exp(np.cumsum(rng.normal(0.0003, 0.008, len(dates)))), index=dates)
    return df, idx_close


# --------------------------------------------------------------------------
# public API
# --------------------------------------------------------------------------
def load_long(start_date: str) -> pd.DataFrame:
    if config.SOURCE == "synthetic":
        df, _ = _synthetic()
    else:
        df = _load_nsedata4me(start_date)
    missing = [c for c in LONG_COLS if c not in df.columns]
    if missing:
        raise RuntimeError(f"data source is missing columns: {missing}")
    df = df[LONG_COLS].copy()
    df["date"] = pd.to_datetime(df["date"]).dt.normalize()
    df["symbol"] = df["symbol"].astype(str).str.upper()
    df["series"] = df["series"].astype(str).str.upper()
    return df[df["date"] >= pd.Timestamp(start_date)]


def load_index_close(start_date: str):
    if config.SOURCE == "synthetic":
        return _synthetic()[1]
    return _load_index_nsedata4me(config.INDEX_NAME, start_date)


def default_start_date() -> str:
    return (pd.Timestamp.today().normalize()
            - timedelta(days=config.LOOKBACK_DAYS)).strftime("%Y-%m-%d")


def to_panels(long: pd.DataFrame):
    """Long frame -> ({field: date x symbol DataFrame}, per-symbol meta DataFrame).

    If NSE reports several series for one symbol/day, EQ wins.
    """
    long = long.copy()
    for f in FIELDS:                      # loaders may hand back object / nullable / string dtypes
        before = int(long[f].notna().sum())
        long[f] = pd.to_numeric(long[f], errors="coerce").astype("float64")
        lost = before - int(long[f].notna().sum())
        if lost:
            log.warning("column %r: %d value(s) were not numeric and were set to NULL", f, lost)
    long = long.assign(_p=(long["series"] == "EQ").astype(int))
    long = (long.sort_values(["date", "symbol", "_p"])
                .drop_duplicates(["date", "symbol"], keep="last"))
    panels = {f: long.pivot(index="date", columns="symbol", values=f).sort_index()
              for f in FIELDS}
    last = long.sort_values("date").groupby("symbol").tail(1).set_index("symbol")
    first = long.groupby("symbol")["date"].min()
    meta = pd.DataFrame({
        "series": last["series"], "isin": last["isin"],
        "first_seen": first, "last_seen": last["date"],
    })
    return panels, meta
