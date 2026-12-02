"""Back up / restore the only data that cannot be regenerated: your scans, their history, industry tags.

    python -m ops.backup                       # -> data/backups/userdata-YYYYMMDD-HHMM.db
    python -m ops.backup restore FILE.db       # merge a backup into the live database

Prices and indicators are NOT included: they are rebuilt from NSEDATA4ME every night.
"""
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from core import config, db

USER_TABLES = ("saved_scans", "scan_runs", "scan_results")


def _copy(dst, src_alias, tables, mode="INSERT"):
    for t in tables:
        cols = ",".join(db.columns(dst, t))
        dst.execute(f"{mode} INTO {t} ({cols}) SELECT {cols} FROM {src_alias}.{t}")


def export(out=None) -> Path:
    out = Path(out or config.DB_PATH.parent / "backups" / f"userdata-{datetime.now():%Y%m%d-%H%M}.db")
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    dst = db.connect(out)
    dst.execute("ATTACH DATABASE ? AS src", (str(config.DB_PATH),))
    dst.execute("BEGIN")
    _copy(dst, "src", USER_TABLES)
    dst.execute("INSERT INTO symbols(symbol, industry) SELECT symbol, industry FROM src.symbols "
                "WHERE industry IS NOT NULL")
    dst.execute("COMMIT")
    dst.execute("DETACH DATABASE src")
    dst.close()
    return out


def restore(path):
    conn = db.connect()
    conn.execute("ATTACH DATABASE ? AS bk", (str(path),))
    conn.execute("BEGIN IMMEDIATE")
    try:
        _copy(conn, "bk", USER_TABLES, "INSERT OR REPLACE")
        conn.execute("UPDATE symbols SET industry = (SELECT industry FROM bk.symbols b WHERE b.symbol = symbols.symbol) "
                     "WHERE symbol IN (SELECT symbol FROM bk.symbols WHERE industry IS NOT NULL)")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("DETACH DATABASE bk")


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["restore"] and len(argv) == 2:
        restore(argv[1]); print("restored", argv[1])
    elif not argv:
        print("backup written:", export())
    else:
        print(__doc__); return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
