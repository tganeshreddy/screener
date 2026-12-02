"""Nightly orchestration:  sync -> load -> universe -> indicators -> SQLite.

    python -m worker.run_nightly              # normal run (idempotent per date)
    python -m worker.run_nightly --no-sync    # skip sync.py (data already fresh)
    python -m worker.run_nightly --force      # rebuild even if date unchanged
"""
import argparse
import logging
import sys
import time
import traceback

import pandas as pd

from core import config, notify
from . import data_source, indicators, resample, store, sync_runner, universe

log = logging.getLogger("nightly")


def build_tables(panels: dict, meta: pd.DataFrame, index_close, today=None):
    """Pure function: panels -> (eligible symbols, {table: long DataFrame})."""
    eligible = universe.eligible_symbols(panels, meta)
    if len(eligible) == 0:
        raise RuntimeError("universe is empty - check filters / units (MIN_TURNOVER)")
    log.info("eligible universe: %d of %d symbols", len(eligible), panels["close"].shape[1])

    p = {k: v[eligible] for k, v in panels.items()}
    p = indicators.bridge_gaps(p, config.MAX_GAP_FFILL)

    daily = indicators.compute_daily(p, index_close)
    tables = {"daily": store.wide_to_long(daily, config.KEEP_DAILY)}

    for name, rule, spec, keep in (
        ("weekly", "W-FRI", indicators.WEEKLY, config.KEEP_WEEKLY),
        ("monthly", "M", indicators.MONTHLY, config.KEEP_MONTHLY),
    ):
        tf_panels, complete = resample.resample_panels(p, rule, today)
        fields = indicators.compute_tf(tf_panels, spec)
        long = store.wide_to_long(fields, keep)
        long["is_complete"] = long["date"].map(
            dict(zip(complete.index.strftime("%Y-%m-%d"), complete.values))).astype(int)
        tables[name] = long
    return eligible, tables


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-sync", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    t0 = time.time()

    try:
        conn = store.connect()
        last_in_db = store.get_meta(conn, "last_date")

        if config.SOURCE != "synthetic" and not args.no_sync:
            sync_runner.run_sync()
            synced = sync_runner.last_synced_date()
            if synced and synced == last_in_db and not args.force:
                log.info("no new trading day since %s - nothing to do", last_in_db)
                return 0

        start = data_source.default_start_date()
        log.info("loading data since %s from %s", start, config.SOURCE)
        panels, sym_meta = data_source.to_panels(data_source.load_long(start))
        last_date = panels["close"].index.max().strftime("%Y-%m-%d")
        if last_date == last_in_db and not args.force:
            log.info("latest data (%s) already in DB - nothing to do", last_date)
            return 0

        index_close = data_source.load_index_close(start)
        eligible, tables = build_tables(panels, sym_meta, index_close)
        store.replace_all(conn, tables, sym_meta, eligible, {
            "last_date": last_date, "built_at": pd.Timestamp.now(tz="Asia/Kolkata").isoformat(),
            "eligible_count": len(eligible)})
        log.info("done: %s, %d symbols, %.0fs", last_date, len(eligible), time.time() - t0)
        return 0
    except Exception as exc:
        log.error("nightly run failed: %s\n%s", exc, traceback.format_exc())
        notify.send(f"❌ nse-screener nightly failed: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
