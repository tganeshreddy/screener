"""Read-side queries for scan history (used by the API, alerts and the CLI)."""
import json

from core import db


def _parse(rows):
    for r in rows:
        r["snapshot"] = json.loads(r.pop("snapshot_json") or "{}")
    return rows


def runs(conn, scan_id):
    """[{run_date, hit_count, new_count, dropped_count}] newest first."""
    res = db.fetch_all(conn, "SELECT run_date, symbol FROM scan_results WHERE scan_id=? ORDER BY run_date",
                       (scan_id,))
    by_date = {}
    for r in res:
        by_date.setdefault(r["run_date"], set()).add(r["symbol"])
    out, prev = [], set()
    for run in db.fetch_all(conn, "SELECT run_date, hit_count, alerted_at FROM scan_runs "
                                  "WHERE scan_id=? ORDER BY run_date", (scan_id,)):
        cur = by_date.get(run["run_date"], set())
        run["new_count"], run["dropped_count"] = len(cur - prev), len(prev - cur)
        out.append(run)
        prev = cur
    return out[::-1]


def results_for(conn, scan_id, run_date):
    rows = db.fetch_all(conn, "SELECT symbol, close, snapshot_json FROM scan_results "
                              "WHERE scan_id=? AND run_date=? ORDER BY symbol", (scan_id, run_date))
    return _parse(rows)


def changes(conn, scan_id, run_date):
    """Entrants / exits versus the previous run: {previous_date, new, dropped, kept}."""
    prev = db.fetch_one(conn, "SELECT MAX(run_date) AS d FROM scan_runs WHERE scan_id=? AND run_date<?",
                        (scan_id, run_date))["d"]
    cur = {r["symbol"] for r in db.fetch_all(
        conn, "SELECT symbol FROM scan_results WHERE scan_id=? AND run_date=?", (scan_id, run_date))}
    old = {r["symbol"] for r in db.fetch_all(
        conn, "SELECT symbol FROM scan_results WHERE scan_id=? AND run_date=?", (scan_id, prev))} if prev else set()
    return {"previous_date": prev, "new": sorted(cur - old), "dropped": sorted(old - cur),
            "kept": sorted(cur & old)}


def symbol_frequency(conn, scan_id):
    return db.fetch_all(conn, """
        SELECT symbol, COUNT(*) AS days_hit, MIN(run_date) AS first_hit, MAX(run_date) AS last_hit
        FROM scan_results WHERE scan_id=? GROUP BY symbol ORDER BY days_hit DESC, last_hit DESC, symbol""",
        (scan_id,))


def symbol_history(conn, symbol):
    """Every scan (and date) that ever flagged this symbol."""
    return db.fetch_all(conn, """
        SELECT s.id AS scan_id, s.name, r.run_date FROM scan_results r
        JOIN saved_scans s ON s.id = r.scan_id
        WHERE r.symbol=? ORDER BY r.run_date DESC, s.name""", (symbol.upper(),))
