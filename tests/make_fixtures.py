"""Dump real service responses for the Node UI smoke test:  python tests/make_fixtures.py out.json"""
import json
import sys

from api import service as S
from core import db


def build():
    conn = db.connect_ro()
    fx = {"GET /api/health": S.health(conn), "GET /api/presets": S.presets_list(conn)}
    for tf in ("daily", "weekly", "monthly"):
        fx[f"GET /api/fields?timeframe={tf}"] = S.fields(conn, tf)
    scans = S.scans_list(conn)
    fx["GET /api/scans"] = scans
    fx["POST /api/scan/preview"] = S.preview(
        conn, {"all": [{"left": "tt_pass", "op": "==", "right": 1}], "sort": {"by": "rs_rating"}})
    # a scan that has hits, so the history tables are not empty
    best = max(scans, key=lambda s: s["last_hit_count"] or 0)
    sid = best["id"]
    runs = S.scan_runs(conn, sid)
    fx["GET /api/scans/%d/runs" % sid] = runs
    for r in runs["runs"][:5]:
        fx["GET /api/scans/%d/results/%s" % (sid, r["run_date"])] = S.scan_results(conn, sid, r["run_date"])
    fx["GET /api/scans/%d/symbols" % sid] = S.scan_symbols(conn, sid)
    fx["GET /api/scans/%d/stats" % sid] = S.scan_stats(conn, sid)
    sym = S.scan_results(conn, sid, runs["runs"][0]["run_date"])["rows"][0]["symbol"]
    for tf in ("daily", "weekly", "monthly"):
        fx[f"GET /api/symbols/{sym}/ohlc?timeframe={tf}"] = S.ohlc(conn, sym, tf)
    fx["_meta"] = {"scan_id": sid, "symbol": sym}
    return fx


if __name__ == "__main__":
    json.dump(build(), open(sys.argv[1], "w"))
