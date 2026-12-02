"""Did this scan work?  Forward returns of past hits vs. the whole universe."""
import numpy as np
import pandas as pd

from core import db

HORIZONS = (1, 5, 10, 20)


def forward_returns(conn, scan_id, horizons=HORIZONS):
    hits = pd.DataFrame(db.fetch_all(
        conn, "SELECT run_date AS date, symbol FROM scan_results WHERE scan_id=?", (scan_id,)))
    if hits.empty:
        return {"hits": 0, "horizons": {}}
    px = pd.read_sql_query("SELECT date, symbol, close FROM daily", conn)
    close = px.pivot(index="date", columns="symbol", values="close").sort_index()

    out = {}
    for h in horizons:
        fwd = (close.shift(-h) / close - 1) * 100            # return h bars after each date
        stacked = fwd.stack().rename("ret").reset_index()
        merged = hits.merge(stacked, on=["date", "symbol"], how="left")
        r = merged["ret"].dropna()
        base_dates = fwd.loc[fwd.index.isin(hits["date"].unique())]
        base = base_dates.stack().mean() if base_dates.size else np.nan
        if r.empty:
            out[h] = {"n": 0}
            continue
        out[h] = {"n": int(len(r)), "win_rate": round(float((r > 0).mean() * 100), 1),
                  "avg": round(float(r.mean()), 2), "median": round(float(r.median()), 2),
                  "best": round(float(r.max()), 2), "worst": round(float(r.min()), 2),
                  "universe_avg": None if pd.isna(base) else round(float(base), 2),
                  "edge": None if pd.isna(base) else round(float(r.mean() - base), 2)}
    return {"hits": int(len(hits)), "dates": int(hits["date"].nunique()), "horizons": out}
