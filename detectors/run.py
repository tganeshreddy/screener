"""Compute pattern signals from the `daily` table into the `signals` table.

    python -m detectors.run            # skips if signals already match daily's last date
    python -m detectors.run --force
    python -m detectors.run --only vcp,streaks

Failure isolation: each detector runs in its own try/except. A broken detector is
skipped (its columns simply absent); the others are still written. If *every*
detector fails, the previous signals table is left untouched.
"""
import argparse
import logging
import sys
import traceback

import pandas as pd

from core import config, db, tables
from .registry import DETECTORS

log = logging.getLogger("detectors")

BASE_NEEDS = sorted({c for m in DETECTORS.values() for c in m.NEEDS})


def load_wide(conn, needs) -> dict:
    cols = ", ".join(sorted(set(needs)))
    df = pd.read_sql_query(f"SELECT date, symbol, {cols} FROM daily", conn)
    if df.empty:
        raise RuntimeError("daily table is empty - run `python -m worker.run_nightly` first")
    df["date"] = pd.to_datetime(df["date"])
    for c in sorted(set(needs)):          # older/odd databases may hold numbers as TEXT
        if not pd.api.types.is_float_dtype(df[c]):
            before = int(df[c].notna().sum())
            df[c] = pd.to_numeric(df[c], errors="coerce").astype("float64")
            log.warning("daily.%s was stored as %s; converted to numbers (%d unreadable values dropped). "
                        "Rebuild with `python -m worker.run_nightly --force`.",
                        c, "text", before - int(df[c].notna().sum()))
    return {c: df.pivot(index="date", columns="symbol", values=c).sort_index()
            for c in sorted(set(needs))}


def run_detectors(wide: dict, only=None):
    """Returns ({detector: {col: frame}}, {detector: error string})."""
    results, errors = {}, {}
    for name, mod in DETECTORS.items():
        if only and name not in only:
            continue
        try:
            missing = [c for c in mod.NEEDS if c not in wide]
            if missing:
                raise KeyError(f"daily table lacks columns {missing}")
            results[name] = mod.compute({c: wide[c] for c in mod.NEEDS})
        except Exception as exc:
            errors[name] = f"{type(exc).__name__}: {exc}"
            log.error("detector %s failed: %s\n%s", name, exc, traceback.format_exc())
    return results, errors


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--only", default="")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    try:
        conn = db.connect()
        last = db.get_meta(conn, "last_date")
        if not last:
            raise RuntimeError("no data yet (meta.last_date missing) - run the worker first")
        if db.get_meta(conn, "signals_date") == last and not args.force:
            log.info("signals already up to date for %s", last)
            return 0

        only = {s for s in args.only.split(",") if s}
        wide = load_wide(conn, BASE_NEEDS)
        results, errors = run_detectors(wide, only or None)
        if not results:
            raise RuntimeError(f"all detectors failed: {errors}")

        fields = {"close": wide["close"]}
        for cols in results.values():
            fields.update(cols)
        keep = wide["close"].shape[0]
        long = tables.wide_to_long(fields, keep).drop(columns=["close"])

        with db.transaction(conn):
            tables.rebuild_table(conn, "signals", long)
            db.set_meta(conn, "signals_date", last)
            db.set_meta(conn, "signals_errors", ";".join(f"{k}={v}" for k, v in errors.items()))
        log.info("signals: %d rows, detectors ok=%s failed=%s", len(long), sorted(results), sorted(errors))
        return 1 if errors else 0
    except Exception as exc:
        log.error("detectors failed: %s", exc)
        from core import notify
        notify.send(f"❌ detectors failed: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
