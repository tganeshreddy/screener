"""Tiny in-process scheduler (for Docker; on a plain host just use cron).

Runs the pipeline on weekdays at each SCHEDULE_TIMES slot (IST). A slot may fire
up to 3 hours after its time (so a container restart does not lose the run), and
each slot fires once per day. The pipeline itself is idempotent, so a second
slot on a normal day returns immediately ("no new trading day").

    python -m ops.scheduler          # loop forever
    python -m ops.scheduler --once   # run the pipeline now and exit
"""
import argparse
import logging
import os
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from core import db
from . import pipeline

log = logging.getLogger("scheduler")
IST = ZoneInfo("Asia/Kolkata")
SLOTS = [s.strip() for s in os.environ.get("SCHEDULE_TIMES", "18:30,20:30").split(",") if s.strip()]
WINDOW_MIN = 180


def due_slot(now: datetime, done: set):
    """Return the slot ('HH:MM') that should run now, or None. Pure, so it is testable."""
    if now.weekday() > 4:
        return None
    for slot in SLOTS:
        hh, mm = map(int, slot.split(":"))
        start = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        age = (now - start).total_seconds() / 60
        key = f"{now.date()}:{slot}"
        if 0 <= age < WINDOW_MIN and key not in done:
            return slot
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.once:
        return pipeline.main([])

    conn = db.connect()
    log.info("scheduler started; slots %s IST (weekdays)", SLOTS)
    while True:
        now = datetime.now(IST)
        slot = due_slot(now, {r[0].removeprefix("sched:") for r in
                              conn.execute("SELECT key FROM meta WHERE key LIKE 'sched:%'")})
        if slot:
            db.set_meta(conn, f"sched:{now.date()}:{slot}", now.isoformat())   # mark first: no double fire
            log.info("running pipeline for slot %s", slot)
            pipeline.main([])
            conn.execute("DELETE FROM meta WHERE key LIKE 'sched:%' AND key < ?",
                         (f"sched:{now.date()}",))                             # tidy old markers
        time.sleep(30)


if __name__ == "__main__":
    sys.exit(main())
