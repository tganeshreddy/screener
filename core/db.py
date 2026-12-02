"""Shared SQLite access. Every module talks to the others only through this DB.

Tables owned by each module
  worker      daily, weekly, monthly, symbols, meta(last_date, ...)
  detectors   signals                      (rebuilt nightly, derived)
  scans       saved_scans, scan_runs, scan_results   (USER DATA - back up)
  alerts      scan_runs.alerted_at
"""
import sqlite3
from contextlib import contextmanager

from . import config

STATIC_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS symbols (
    symbol TEXT PRIMARY KEY, isin TEXT, series TEXT, industry TEXT,
    first_seen TEXT, last_seen TEXT, eligible INTEGER NOT NULL DEFAULT 0);

CREATE TABLE IF NOT EXISTS saved_scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE,
    timeframe TEXT NOT NULL DEFAULT 'daily', definition_json TEXT NOT NULL,
    alert_enabled INTEGER NOT NULL DEFAULT 0,
    alert_mode TEXT NOT NULL DEFAULT 'new',          -- 'new' entrants or 'all' hits
    last_run_at TEXT, last_error TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT);

CREATE TABLE IF NOT EXISTS scan_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id INTEGER NOT NULL REFERENCES saved_scans(id) ON DELETE CASCADE,
    run_date TEXT NOT NULL, hit_count INTEGER NOT NULL,
    alerted_at TEXT,
    UNIQUE(scan_id, run_date));

CREATE TABLE IF NOT EXISTS scan_results (
    scan_id INTEGER NOT NULL REFERENCES saved_scans(id) ON DELETE CASCADE,
    run_date TEXT NOT NULL, symbol TEXT NOT NULL,
    close REAL, snapshot_json TEXT,
    PRIMARY KEY (scan_id, run_date, symbol)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_scan_results_symbol ON scan_results(symbol, run_date);
"""

# columns added after the first release: (table, column, ddl)
MIGRATIONS = [
    ("scan_runs", "alerted_at", "ALTER TABLE scan_runs ADD COLUMN alerted_at TEXT"),
    ("saved_scans", "last_run_at", "ALTER TABLE saved_scans ADD COLUMN last_run_at TEXT"),
    ("saved_scans", "last_error", "ALTER TABLE saved_scans ADD COLUMN last_error TEXT"),
    ("saved_scans", "alert_mode",
     "ALTER TABLE saved_scans ADD COLUMN alert_mode TEXT NOT NULL DEFAULT 'new'"),
]


def columns(conn, table):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def table_exists(conn, table) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (table,)).fetchone() is not None


def migrate(conn):
    for table, col, ddl in MIGRATIONS:
        if table_exists(conn, table) and col not in columns(conn, table):
            conn.execute(ddl)


def connect(path=None) -> sqlite3.Connection:
    """Read/write connection (autocommit; use explicit BEGIN for transactions)."""
    path = path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, timeout=60, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(STATIC_SCHEMA)
    migrate(conn)
    return conn


def connect_ro(path=None) -> sqlite3.Connection:
    """Read-only connection for the API; never blocks the nightly writer (WAL)."""
    path = path or config.DB_PATH
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60,
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def transaction(conn):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_meta(conn, key, value):
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def fetch_all(conn, sql, params=()):
    """Rows as list[dict] regardless of the connection's row_factory."""
    cur = conn.execute(sql, params)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, tuple(r))) for r in cur.fetchall()]


def fetch_one(conn, sql, params=()):
    rows = fetch_all(conn, sql, params)
    return rows[0] if rows else None
