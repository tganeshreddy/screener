"""Send alerts for saved scans that have alerts enabled.

    python -m alerts.send             # normal (after `python -m scans.run`)
    python -m alerts.send --dry-run   # print to console, mark nothing as sent
    python -m alerts.send --test      # send a test message to every channel

Rules
  * only each scan's *latest* run is considered, and only if not yet alerted
  * alert_mode 'new' = symbols that entered since the previous run; 'all' = every hit
  * a run is marked alerted once at least one channel accepted it
  * one failing scan/channel never blocks the others
"""
import argparse
import logging
import sys

from core import config, db
from scans import history, runner
from . import channels as ch_mod
from .format import build_messages

log = logging.getLogger("alerts")


def pending(conn):
    """[(scan, run_row)] for alert-enabled scans whose latest run is not alerted yet."""
    out = []
    for scan in runner.list_scans(conn):
        if not scan["alert_enabled"]:
            continue
        run = db.fetch_one(conn, "SELECT * FROM scan_runs WHERE scan_id=? ORDER BY run_date DESC LIMIT 1",
                           (scan["id"],))
        if run and run["alerted_at"] is None:
            out.append((scan, run))
    return out


def messages_for(conn, scan, run):
    """-> (messages, n_to_report). messages == [] when there is nothing worth sending."""
    chg = history.changes(conn, scan["id"], run["run_date"])
    rows = history.results_for(conn, scan["id"], run["run_date"])
    mode = scan["alert_mode"]
    report = chg["new"] if mode == "new" else [r["symbol"] for r in rows]
    if not report and not config.ALERT_SEND_EMPTY:
        return [], 0
    wanted = set(report)
    listed = [r for r in rows if r["symbol"] in wanted] if mode == "new" else rows
    # in 'all' mode put the new entrants first
    if mode == "all":
        new = set(chg["new"])
        listed = sorted(listed, key=lambda r: (r["symbol"] not in new, r["symbol"]))
    return build_messages(scan["name"], run["run_date"], listed, chg["new"], chg["dropped"],
                          run["hit_count"], mode, config.ALERT_MAX_SYMBOLS), len(report)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--test", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    channels = [ch_mod.Console()] if args.dry_run else ch_mod.active_channels()
    if args.test:
        if not channels:
            log.error("no channel configured (set TELEGRAM_* or NTFY_URL, see .env.example)")
            for line in config.env_report():
                log.error("  %s", line)
            return 1
        ok = [c.send("✅ nse-screener test alert") for c in channels]
        return 0 if all(ok) else 1
    if not channels:
        log.error("no alert channel configured - nothing sent")
        for line in config.env_report():
            log.error("  %s", line)
        return 1

    conn = db.connect()
    failures = 0
    for scan, run in pending(conn):
        try:
            msgs, n = messages_for(conn, scan, run)
            if not msgs:
                log.info("%-40s %s: nothing new", scan["name"], run["run_date"])
                if not args.dry_run:
                    conn.execute("UPDATE scan_runs SET alerted_at=? WHERE id=?", (runner.now_iso(), run["id"]))
                continue
            delivered = [all(c.send(m) for m in msgs) for c in channels]
            if any(delivered):
                if not args.dry_run:
                    conn.execute("UPDATE scan_runs SET alerted_at=? WHERE id=?", (runner.now_iso(), run["id"]))
                log.info("%-40s %s: alerted %d symbols", scan["name"], run["run_date"], n)
            else:
                failures += 1
                log.error("%-40s every channel failed - will retry next run", scan["name"])
        except Exception as exc:
            failures += 1
            log.error("alert for %r failed: %s", scan["name"], exc)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
