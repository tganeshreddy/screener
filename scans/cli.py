"""Manage scans from the terminal.

  python -m scans.cli list
  python -m scans.cli add --name "My scan" --file scan.json [--alert]
  python -m scans.cli compile scan.json          # print the SQL (debugging)
  python -m scans.cli test scan.json [--date 2026-11-27]   # run without saving
  python -m scans.cli history "My scan"
  python -m scans.cli stats "My scan"
  python -m scans.cli delete "My scan"
  python -m scans.cli presets list | install
"""
import argparse
import json
import sys

from core import db
from . import compiler as C, history, presets, runner, stats


def _load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="scans.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    a = sub.add_parser("add"); a.add_argument("--name", required=True); a.add_argument("--file", required=True)
    a.add_argument("--alert", action="store_true")
    for name in ("compile", "test"):
        p = sub.add_parser(name); p.add_argument("file")
        if name == "test":
            p.add_argument("--date")
    for name in ("history", "stats", "delete"):
        p = sub.add_parser(name); p.add_argument("scan")
    pr = sub.add_parser("presets"); pr.add_argument("action", choices=["list", "install"])
    args = ap.parse_args(argv)

    conn = db.connect()
    try:
        if args.cmd == "list":
            for s in runner.list_scans(conn):
                flag = "🔔" if s["alert_enabled"] else "  "
                print(f"{s['id']:>3} {flag} {s['name']:<45} {s['timeframe']:<8} "
                      f"last={s['last_run_date']} hits={s['last_hit_count']} {s['last_error'] or ''}")
        elif args.cmd == "add":
            sid = runner.create_scan(conn, args.name, _load(args.file), alert_enabled=args.alert)
            print(f"created scan {sid}; run `python -m scans.run` to backfill its history")
        elif args.cmd == "compile":
            comp = C.compile_scan(_load(args.file), C.schema_from_conn(conn))
            print(comp.sql)
        elif args.cmd == "test":
            comp = C.compile_scan(_load(args.file), C.schema_from_conn(conn))
            dates = C.available_dates(conn, comp)
            d = args.date or dates[-1]
            rows = C.execute(conn, comp, d, d, dates=dates)
            print(f"{len(rows)} hits on {d}")
            for r in rows[:50]:
                print("  ", {k: v for k, v in r.items() if k != "date"})
        elif args.cmd == "history":
            s = runner.get_scan(conn, args.scan)
            for r in history.runs(conn, s["id"])[:40]:
                print(f"{r['run_date']}  hits={r['hit_count']:<4} new={r['new_count']:<3} dropped={r['dropped_count']}")
        elif args.cmd == "stats":
            s = runner.get_scan(conn, args.scan)
            print(json.dumps(stats.forward_returns(conn, s["id"]), indent=2))
        elif args.cmd == "delete":
            runner.delete_scan(conn, args.scan); print("deleted")
        elif args.cmd == "presets":
            if args.action == "list":
                for p in presets.PRESETS:
                    print(f"- {p['name']}: {p['description']}")
            else:
                done, skipped = presets.install(conn)
                print(f"installed {len(done)}; skipped {len(skipped)}")
                for n, why in skipped:
                    print("  skipped", n, "-", why)
        return 0
    except (C.ScanError, KeyError, FileNotFoundError) as exc:
        print("error:", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
