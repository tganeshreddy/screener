"""Explain why a stock passes or fails the Minervini trend template and the VCP detector.

    python -m ops.explain RELIANCE
    python -m ops.explain RELIANCE --date 2026-11-27

Every line shows the value, the threshold and PASS/FAIL, using the same thresholds the screener uses
(core/config.py and detectors/params.py), so a mismatch with your own eye is easy to pin down.
"""
import argparse
import sys

from core import config, db
from detectors import params as P


def _f(x, nd=2):
    return "n/a" if x is None else f"{x:,.{nd}f}"


def evaluate(conn, symbol, date=None):
    """-> dict with 'tt' and 'vcp' lists of (label, value_text, ok) and overall flags; None if no data."""
    date = date or db.fetch_one(conn, "SELECT MAX(date) d FROM daily WHERE symbol=?", (symbol,))["d"]
    d = db.fetch_one(conn, "SELECT * FROM daily WHERE symbol=? AND date=?", (symbol, date)) if date else None
    if not d:
        return None
    s = (db.fetch_one(conn, "SELECT * FROM signals WHERE symbol=? AND date=?", (symbol, date))
         if db.table_exists(conn, "signals") else None) or {}

    def gt(a, b):
        return a is not None and b is not None and a > b

    def ge(a, b):
        return a is not None and b is not None and a >= b

    c = d["close"]
    tt = [
        ("close > 150-day SMA", f"{_f(c)} vs {_f(d['sma_150'])}", gt(c, d["sma_150"])),
        ("close > 200-day SMA", f"{_f(c)} vs {_f(d['sma_200'])}", gt(c, d["sma_200"])),
        ("150-day SMA > 200-day SMA", f"{_f(d['sma_150'])} vs {_f(d['sma_200'])}", gt(d["sma_150"], d["sma_200"])),
        (f"200-day SMA rising >= {config.TT_SMA200_UP_DAYS} days", f"{d['sma200_up_days']:.0f} days",
         ge(d["sma200_up_days"], config.TT_SMA200_UP_DAYS)),
        ("50-day SMA > 150 and 200", f"{_f(d['sma_50'])} vs {_f(d['sma_150'])} / {_f(d['sma_200'])}",
         gt(d["sma_50"], d["sma_150"]) and gt(d["sma_50"], d["sma_200"])),
        ("close > 50-day SMA", f"{_f(c)} vs {_f(d['sma_50'])}", gt(c, d["sma_50"])),
        (f">= {config.TT_MIN_ABOVE_LOW:.0f}% above 52-week low", f"{_f(d['pct_from_low_52w'], 1)}%",
         ge(d["pct_from_low_52w"], config.TT_MIN_ABOVE_LOW)),
        (f"within {config.TT_MAX_BELOW_HIGH:.0f}% of 52-week high", f"{_f(d['pct_from_high_52w'], 1)}%",
         ge(d["pct_from_high_52w"], -config.TT_MAX_BELOW_HIGH)),
        (f"RS rating >= {config.TT_MIN_RS:.0f}", _f(d["rs_rating"], 0), ge(d["rs_rating"], config.TT_MIN_RS)),
    ]
    tt_ok = all(ok for _, _, ok in tt)

    d1, d2, d3 = s.get("vcp_d1"), s.get("vcp_d2"), s.get("vcp_d3")
    pivot, pct = s.get("pivot_price"), s.get("pct_to_pivot")
    vcp = [
        ("segment depths shrink (old > mid > new)", f"{_f(d1, 1)}% > {_f(d2, 1)}% > {_f(d3, 1)}%",
         gt(d1, d2) and gt(d2, d3)),
        (f"contractions >= {P.MIN_CONTRACTIONS}", _f(s.get("contractions"), 0), ge(s.get("contractions"), P.MIN_CONTRACTIONS)),
        (f"newest segment depth <= {P.MAX_LAST_DEPTH:.0f}%", f"{_f(d3, 1)}%", d3 is not None and d3 <= P.MAX_LAST_DEPTH),
        (f"whole base depth <= {P.MAX_BASE_DEPTH:.0f}%", f"{_f(s.get('base_depth'), 1)}%",
         s.get("base_depth") is not None and s["base_depth"] <= P.MAX_BASE_DEPTH),
        (f"volume dry-up (10d / 50d) <= {P.MAX_DRYUP:.2f}", _f(s.get("vol_dryup")),
         s.get("vol_dryup") is not None and s["vol_dryup"] <= P.MAX_DRYUP),
    ]
    base_ok = all(ok for _, _, ok in vcp[1:])         # same gate the detector uses
    setup = [("close at/below pivot", f"{_f(c)} vs pivot {_f(pivot)}", pivot is not None and c <= pivot),
             (f"within {P.NEAR_PIVOT_PCT:.0f}% of pivot", f"{_f(pct, 1)}% below",
              pct is not None and pct <= P.NEAR_PIVOT_PCT)]
    brk = [("close above pivot", f"{_f(c)} vs pivot {_f(pivot)}", pivot is not None and c > pivot),
           (f"volume >= {P.BREAKOUT_VOL}x prior 20-day average", f"{_f(d['vol_ratio_20'])}x",
            ge(d["vol_ratio_20"], P.BREAKOUT_VOL))]
    return {"symbol": symbol, "date": date, "close": c, "tt": tt, "tt_ok": tt_ok, "tt_stored": d["tt_pass"],
            "vcp": vcp, "setup": setup, "breakout": brk, "base_ok": base_ok,
            "vcp_setup": base_ok and all(ok for _, _, ok in setup),
            "vcp_breakout": base_ok and all(ok for _, _, ok in brk),
            "vcp_flag_stored": s.get("vcp_flag"), "vcp_breakout_stored": s.get("vcp_breakout"),
            "pivot": pivot}


def _show(title, rows):
    print(f"\n{title}")
    for label, value, ok in rows:
        print(f"  {'PASS' if ok else 'FAIL'}  {label:<48} {value}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("symbol")
    ap.add_argument("--date")
    args = ap.parse_args(argv)
    try:
        conn = db.connect_ro()
    except Exception:
        print("database not found - run the worker first"); return 1
    r = evaluate(conn, args.symbol.upper(), args.date)
    if not r:
        print(f"no data for {args.symbol.upper()}" + (f" on {args.date}" if args.date else "") +
              " (it may not be in the eligible universe: price, turnover, EQ series filters)")
        return 1
    print(f"{r['symbol']}  {r['date']}  close {_f(r['close'])}")
    _show("Minervini trend template", r["tt"])
    print(f"  => trend template: {'PASS' if r['tt_ok'] else 'FAIL'}  (stored tt_pass={r['tt_stored']})")
    _show("VCP base", r["vcp"])
    _show("VCP setup (price just under pivot)", r["setup"])
    _show("VCP breakout (price through pivot)", r["breakout"])
    print(f"  => VCP setup: {'PASS' if r['vcp_setup'] else 'FAIL'}  (stored vcp_flag={r['vcp_flag_stored']})"
          f"   VCP breakout: {'PASS' if r['vcp_breakout'] else 'FAIL'}  (stored vcp_breakout={r['vcp_breakout_stored']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
