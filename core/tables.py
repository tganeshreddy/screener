"""Generic frame <-> SQLite helpers shared by worker and detectors."""
import logging

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

def wide_to_long(fields: dict, keep_rows: int) -> pd.DataFrame:
    """{name: date x symbol frame} -> long frame (date, symbol, <fields...>),
    last `keep_rows` bars only, rows without a close dropped."""
    close = fields["close"].iloc[-keep_rows:]
    dates, symbols = close.index, close.columns
    n_d, n_s = len(dates), len(symbols)
    data = {
        "date": np.repeat(dates.strftime("%Y-%m-%d").to_numpy(object), n_s),
        "symbol": np.tile(symbols.to_numpy(object), n_d),
    }
    for name, frame in fields.items():
        arr = frame.reindex(index=dates, columns=symbols).to_numpy().ravel()
        if arr.dtype.kind in "OUS":       # object/str -> numbers (never store prices as TEXT)
            arr = pd.to_numeric(pd.Series(arr), errors="coerce").to_numpy(dtype="float64")
        data[name] = arr
    df = pd.DataFrame(data)
    return df[df["close"].notna()].reset_index(drop=True)


def _sql_type(dtype) -> str:
    if pd.api.types.is_bool_dtype(dtype) or pd.api.types.is_integer_dtype(dtype):
        return "INTEGER"
    if pd.api.types.is_float_dtype(dtype):
        return "REAL"
    return "TEXT"


def _insert(conn, table, df, chunk=50_000):
    cols = list(df.columns)
    sql = f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})"
    float_cols = [c for c in cols if pd.api.types.is_float_dtype(df[c])]
    for start in range(0, len(df), chunk):
        part = df.iloc[start:start + chunk].copy()
        part[float_cols] = part[float_cols].round(4)
        obj = part.astype(object).where(part.notna(), None)
        conn.executemany(sql, obj.itertuples(index=False, name=None))


def rebuild_table(conn, table, df):
    """Call inside an open transaction."""
    bad = [c for c, t in df.dtypes.items() if c not in ("date", "symbol") and _sql_type(t) == "TEXT"]
    if bad:
        raise ValueError(f"refusing to write non-numeric dtype to {table}: {bad}")
    coldefs = ", ".join(
        f"{c} {_sql_type(t)}" + (" NOT NULL" if c in ("date", "symbol") else "")
        for c, t in df.dtypes.items())
    conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.execute(f"CREATE TABLE {table} ({coldefs}, PRIMARY KEY (symbol, date)) WITHOUT ROWID")
    _insert(conn, table, df)
    conn.execute(f"CREATE INDEX idx_{table}_date ON {table}(date)")
