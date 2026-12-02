"""Pipeline entry point:  python -m scans.run [--backfill] [--scan NAME ...]

Runs every saved scan for the trading days it has not seen yet (first run of a
scan backfills its whole history). One failing scan never stops the others;
the exit code is 1 if any scan failed.
"""
import argparse
import logging
import sys

from core import db
from . import runner

log = logging.getLogger("scans")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", action="store_true", help="rewrite the full history of every scan")
    ap.add_argument("--scan", action="append", help="only this scan (name or id); repeatable")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    conn = db.connect()
    if not db.get_meta(conn, "last_date"):
        log.error("no data yet - run `python -m worker.run_nightly` first")
        return 1
    from core import config
    log.info("database: %s", config.DB_PATH.resolve())
    if not runner.list_scans(conn):
        log.warning("no saved scans in this database - install the starter set with "
                    "`python -m scans.cli presets install`, or save one in the UI")
        return 0
    results = runner.run_all(conn, "backfill" if args.backfill else "auto", set(args.scan or []))
    failed = [r for r in results if r["error"]]
    for r in results:
        if r["error"]:
            log.error("FAIL %-40s %s", r["name"], r["error"])
        else:
            log.info("ok   %-40s dates=%-3d latest=%s hits=%d", r["name"], r["dates_run"],
                     r["latest_date"], r["latest_hits"])
    log.info("%d scans, %d failed", len(results), len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
