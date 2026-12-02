"""SQLite layer.

Price/indicator tables (daily, weekly, monthly) are a *derived cache*: they are
rebuilt from Parquet inside a single transaction every night, so retroactive
split/bonus adjustments can never leave stale indicators behind. Readers (the
API) keep seeing the previous snapshot until the commit (WAL mode).

User data (saved_scans, scan_runs, scan_results, symbols.industry) is never
touched by the rebuild - back these up.
"""
import logging

import pandas as pd

from core import config
from core import tables as tables_mod
from core.db import connect, get_meta, set_meta  # noqa: F401  (re-exported)
from core.tables import wide_to_long  # noqa: F401  (re-exported)

log = logging.getLogger(__name__)

def replace_all(conn, tables: dict, symbols_meta: pd.DataFrame, eligible: pd.Index, meta: dict):
    """Atomically swap in the new snapshot. `tables` = {name: long DataFrame}."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        for name, df in tables.items():
            tables_mod.rebuild_table(conn, name, df)
            log.info("%-8s %9d rows", name, len(df))

        conn.execute("UPDATE symbols SET eligible=0")
        elig = set(eligible)
        rows = [(s, r["isin"], r["series"], r["first_seen"].strftime("%Y-%m-%d"),
                 r["last_seen"].strftime("%Y-%m-%d"), int(s in elig))
                for s, r in symbols_meta.iterrows()]
        # industry is deliberately absent from the SET list: it is user data
        conn.executemany(
            "INSERT INTO symbols(symbol,isin,series,first_seen,last_seen,eligible) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(symbol) DO UPDATE SET "
            "isin=excluded.isin, series=excluded.series, first_seen=excluded.first_seen, "
            "last_seen=excluded.last_seen, eligible=excluded.eligible", rows)
        for k, v in meta.items():
            set_meta(conn, k, v)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
