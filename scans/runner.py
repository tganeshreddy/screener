"""Saved scans: CRUD, running (incl. automatic history backfill), isolation per scan."""
import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from core import db
from . import compiler as C

log = logging.getLogger("scans")
NON_SNAPSHOT = ("symbol", "date", "close")


def now_iso():
    return datetime.now(ZoneInfo("Asia/Kolkata")).isoformat(timespec="seconds")


# ------------------------------------------------------------------- CRUD
def get_scan(conn, ref):
    """ref = id (int / digit string) or exact name."""
    if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
        row = db.fetch_one(conn, "SELECT * FROM saved_scans WHERE id=?", (int(ref),))
    else:
        row = db.fetch_one(conn, "SELECT * FROM saved_scans WHERE name=?", (ref,))
    if row is None:
        raise KeyError(f"scan {ref!r} not found")
    row["definition"] = json.loads(row["definition_json"])
    return row


def list_scans(conn):
    rows = db.fetch_all(conn, """
        SELECT s.*, r.run_date AS last_run_date, r.hit_count AS last_hit_count
        FROM saved_scans s
        LEFT JOIN scan_runs r ON r.scan_id = s.id
             AND r.run_date = (SELECT MAX(run_date) FROM scan_runs WHERE scan_id = s.id)
        ORDER BY s.name""")
    for r in rows:
        r["definition"] = json.loads(r["definition_json"])
    return rows


def validate(conn, definition):
    return C.compile_scan(definition, C.schema_from_conn(conn))


def create_scan(conn, name, definition, alert_enabled=False, alert_mode="new"):
    name = (name or "").strip()
    if not name:
        raise C.ScanError("name is required")
    if alert_mode not in ("new", "all"):
        raise C.ScanError("alert_mode must be 'new' or 'all'")
    validate(conn, definition)
    try:
        cur = conn.execute(
            "INSERT INTO saved_scans(name, timeframe, definition_json, alert_enabled, alert_mode, updated_at)"
            " VALUES(?,?,?,?,?,?)",
            (name, definition.get("timeframe", "daily"), json.dumps(definition),
             int(bool(alert_enabled)), alert_mode, now_iso()))
    except Exception as exc:
        if "UNIQUE" in str(exc):
            raise C.ScanError(f"a scan named {name!r} already exists") from exc
        raise
    return cur.lastrowid


def update_scan(conn, scan_id, name=None, definition=None, alert_enabled=None, alert_mode=None):
    """Changing the definition clears the scan's history; the next run re-backfills it."""
    scan = get_scan(conn, scan_id)
    sets, args = [], []
    if name is not None:
        sets.append("name=?"); args.append(name.strip())
    if alert_enabled is not None:
        sets.append("alert_enabled=?"); args.append(int(bool(alert_enabled)))
    if alert_mode is not None:
        if alert_mode not in ("new", "all"):
            raise C.ScanError("alert_mode must be 'new' or 'all'")
        sets.append("alert_mode=?"); args.append(alert_mode)
    reset = False
    if definition is not None:
        validate(conn, definition)
        if definition != scan["definition"]:
            reset = True
            sets += ["definition_json=?", "timeframe=?", "last_error=NULL"]
            args += [json.dumps(definition), definition.get("timeframe", "daily")]
    if not sets:
        return scan["id"], False
    sets.append("updated_at=?"); args.append(now_iso())
    with db.transaction(conn):
        conn.execute(f"UPDATE saved_scans SET {', '.join(sets)} WHERE id=?", (*args, scan["id"]))
        if reset:
            conn.execute("DELETE FROM scan_results WHERE scan_id=?", (scan["id"],))
            conn.execute("DELETE FROM scan_runs WHERE scan_id=?", (scan["id"],))
    return scan["id"], reset


def delete_scan(conn, scan_id):
    scan = get_scan(conn, scan_id)
    with db.transaction(conn):
        conn.execute("DELETE FROM scan_results WHERE scan_id=?", (scan["id"],))
        conn.execute("DELETE FROM scan_runs WHERE scan_id=?", (scan["id"],))
        conn.execute("DELETE FROM saved_scans WHERE id=?", (scan["id"],))


# ----------------------------------------------------------------- running
def _snapshot(row):
    snap = {k: (round(v, 4) if isinstance(v, float) else v)
            for k, v in row.items() if k not in NON_SNAPSHOT}
    return json.dumps(snap)


def run_scan(conn, ref, mode="auto"):
    """mode: auto (new dates; full backfill on first run) | backfill (rewrite all) | latest."""
    scan = get_scan(conn, ref)
    try:
        comp = C.compile_scan(scan["definition"], C.schema_from_conn(conn))
        dates = C.available_dates(conn, comp)
        evaluable = dates[comp.warm_bars:]
        if not evaluable:
            raise C.ScanError(f"not enough history ({len(dates)} bars) for this scan")

        last_run = db.fetch_one(conn, "SELECT MAX(run_date) AS d FROM scan_runs WHERE scan_id=?",
                                (scan["id"],))["d"]
        if mode == "latest":
            todo = [evaluable[-1]]
        elif mode == "backfill" or last_run is None:
            todo = evaluable
        else:
            todo = [d for d in evaluable if d > last_run]

        n_hits = 0
        if todo:
            rows = C.execute(conn, comp, todo[0], todo[-1], dates=dates)
            by_date = {d: [] for d in todo}
            for r in rows:
                if r["date"] in by_date:
                    by_date[r["date"]].append(r)
            with db.transaction(conn):
                for d in todo:
                    prev = db.fetch_one(conn, "SELECT alerted_at FROM scan_runs WHERE scan_id=? AND run_date=?",
                                        (scan["id"], d))
                    conn.execute("DELETE FROM scan_results WHERE scan_id=? AND run_date=?", (scan["id"], d))
                    conn.execute("DELETE FROM scan_runs WHERE scan_id=? AND run_date=?", (scan["id"], d))
                    conn.execute("INSERT INTO scan_runs(scan_id, run_date, hit_count, alerted_at) VALUES(?,?,?,?)",
                                 (scan["id"], d, len(by_date[d]), prev["alerted_at"] if prev else None))
                    conn.executemany(
                        "INSERT INTO scan_results(scan_id, run_date, symbol, close, snapshot_json) VALUES(?,?,?,?,?)",
                        [(scan["id"], d, r["symbol"], r.get("close"), _snapshot(r)) for r in by_date[d]])
                conn.execute("UPDATE saved_scans SET last_run_at=?, last_error=NULL WHERE id=?",
                             (now_iso(), scan["id"]))
            n_hits = len(by_date[todo[-1]])
        else:
            conn.execute("UPDATE saved_scans SET last_run_at=?, last_error=NULL WHERE id=?",
                         (now_iso(), scan["id"]))
        return {"scan_id": scan["id"], "name": scan["name"], "dates_run": len(todo),
                "latest_date": todo[-1] if todo else last_run, "latest_hits": n_hits, "error": None}
    except Exception as exc:
        conn.execute("UPDATE saved_scans SET last_error=?, last_run_at=? WHERE id=?",
                     (f"{type(exc).__name__}: {exc}"[:500], now_iso(), scan["id"]))
        raise


def run_all(conn, mode="auto", only=None):
    """Run every saved scan; one broken scan never stops the others."""
    results = []
    for scan in list_scans(conn):
        if only and scan["name"] not in only and str(scan["id"]) not in only:
            continue
        try:
            results.append(run_scan(conn, scan["id"], mode))
        except Exception as exc:
            log.error("scan %r failed: %s", scan["name"], exc)
            results.append({"scan_id": scan["id"], "name": scan["name"], "error": str(exc),
                            "dates_run": 0, "latest_date": None, "latest_hits": 0})
    return results
