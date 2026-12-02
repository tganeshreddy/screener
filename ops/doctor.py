"""Health report for the database. Run it after the first real sync and whenever something looks off.

    python -m ops.doctor

Checks: data freshness, row counts, numbers stored as TEXT, columns that are mostly empty on the
latest day, and whether the key signals (RS rating, trend template, VCP) are populated.
Exit code 1 if it finds a real problem.
"""
import sys

from core import config, db

NUMERIC_SKIP = {"date", "symbol"}


def main() -> int:
    try:
        conn = db.connect_ro()
    except Exception:
        print(f"PROBLEM: no database at {config.DB_PATH.resolve()} - run `python -m worker.run_nightly` first, "
              "or check DB_PATH in .env points where your data really is")
        return 1
    problems, warnings = [], []
    size = config.DB_PATH.stat().st_size / 1e6 if config.DB_PATH.exists() else 0
    print(f"database       : {config.DB_PATH.resolve()}  ({size:,.0f} MB)"
          f"   .env loaded: {'yes' if config.DOTENV_LOADED else 'no (using process environment/defaults)'}")
    meta = {r["key"]: r["value"] for r in db.fetch_all(conn, "SELECT key, value FROM meta")}
    last = meta.get("last_date")
    print(f"data date      : {last}   signals date: {meta.get('signals_date')}   "
          f"eligible stocks: {meta.get('eligible_count')}   built: {meta.get('built_at')}")
    if not last:
        problems.append("no data (meta.last_date missing)")
    if last and meta.get("signals_date") != last:
        warnings.append(f"signals are stale (signals_date={meta.get('signals_date')}) - run `python -m detectors.run`")
    if meta.get("signals_errors"):
        warnings.append(f"detector errors: {meta['signals_errors']}")

    for t in ("daily", "weekly", "monthly", "signals"):
        if not db.table_exists(conn, t):
            (warnings if t == "signals" else problems).append(f"table {t} is missing")
            continue
        r = db.fetch_one(conn, f"SELECT COUNT(*) n, COUNT(DISTINCT symbol) s, MIN(date) a, MAX(date) b FROM {t}")
        print(f"{t:<8}: {r['n']:>9,} rows  {r['s']:>5} symbols  {r['a']} .. {r['b']}")
        cols = [c for c in db.columns(conn, t) if c not in NUMERIC_SKIP]
        sel = ", ".join(f"SUM(typeof({c})='text')" for c in cols)
        row = conn.execute(f"SELECT {sel} FROM {t}").fetchone()
        texty = [c for c, n in zip(cols, row) if n]
        if texty:
            problems.append(f"{t}: numbers stored as TEXT in {texty} -> run `python -m worker.run_nightly --force`")
        if t in ("daily", "signals") and last:
            sel = ", ".join(f"AVG({c} IS NULL)" for c in cols)
            row = conn.execute(f"SELECT {sel} FROM {t} WHERE date=?", (last,)).fetchone()
            empty = [f"{c}({v:.0%})" for c, v in zip(cols, row) if v is not None and v > 0.6]
            if empty:
                warnings.append(f"{t}: mostly empty on {last}: {', '.join(empty[:8])}")

    if last and db.table_exists(conn, "daily"):
        try:
            d = db.fetch_one(conn, "SELECT SUM(tt_pass) tt, COUNT(rs_rating) rs, SUM(brk_52w) hi, "
                                   "SUM(adr_pct_20>=4) adr FROM daily WHERE date=?", (last,))
            print(f"latest day     : RS rated {d['rs']}, trend-template passes {d['tt']}, "
                  f"52w breakouts {d['hi']}, ADR>=4% {d['adr']}")
            if d["rs"] == 0:
                problems.append("no RS ratings on the latest day (needs >=126 bars of history)")
        except Exception as exc:
            warnings.append(f"could not compute latest-day stats ({exc})")
        if db.table_exists(conn, "signals"):
            try:
                s = db.fetch_one(conn, "SELECT SUM(vcp_flag) f, SUM(vcp_breakout) b, SUM(contractions>=2) c "
                                       "FROM signals WHERE date=?", (last,))
                print(f"               : VCP setups {s['f']}, VCP breakouts {s['b']}, 2-contraction bases {s['c']}")
            except Exception as exc:
                warnings.append(f"could not read VCP signals ({exc})")
        n = db.fetch_one(conn, "SELECT COUNT(*) n FROM saved_scans")["n"]
        print(f"saved scans    : {n}")
        if n == 0:
            warnings.append("no saved scans in THIS database - install the starter set with "
                            "`python -m scans.cli presets install` (or the UI button), then `python -m scans.run`")

    for w in warnings:
        print("WARNING:", w)
    for p in problems:
        print("PROBLEM:", p)
    print("OK" if not problems else f"{len(problems)} problem(s) found")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
