"""All API logic, free of any web framework (so it can be tested without one).

Reads take a read-only connection, writes a read/write connection.
Raises ScanError (-> HTTP 400) and KeyError (-> HTTP 404); main.py maps them.
"""
import math

from core import config, db
from scans import compiler as C, history, presets, runner, stats

OPS = [">", ">=", "<", "<=", "==", "!=", "between", "crosses_above", "crosses_below"]

GROUPS = [  # (group label, predicate on column name) - first match wins
    ("Price & volume", lambda n: n in {"open", "high", "low", "close", "volume", "turnover", "deliv_pct", "bars"}),
    ("Relative strength", lambda n: n.startswith("rs_")),
    ("Patterns (detectors)", lambda n: n in {"vcp_d1", "vcp_d2", "vcp_d3", "base_depth", "contractions",
                                             "vol_dryup", "pivot_price", "pct_to_pivot", "vcp_flag",
                                             "vcp_breakout", "range_5d_pct", "range_10d_pct",
                                             "ema_spread_pct", "tight_close_days", "higher_low_streak"}
     or n.startswith("days_above")),
    ("Moving averages", lambda n: n.startswith(("sma", "ema"))),
    ("Returns", lambda n: n.startswith("ret_")),
    ("Volatility", lambda n: n.startswith(("atr", "adr", "range_atr", "nr", "inside"))),
    ("Volume ratios", lambda n: n.startswith(("vol_", "turnover_avg"))),
    ("Highs & breakouts", lambda n: "high" in n or "low_52w" in n or n.startswith(("brk", "pct_from"))),
    ("Momentum", lambda n: n.startswith(("rsi", "macd"))),
    ("Extension", lambda n: n.startswith("dist_")),
    ("Move", lambda n: n in {"chg_1d", "gap_pct", "close_in_range"}),
    ("Flags", lambda n: n in {"tt_pass", "is_complete"}),
]


def _clean(v):
    return None if isinstance(v, float) and not math.isfinite(v) else v


# ---------------------------------------------------------------- meta
def health(conn):
    meta = {r["key"]: r["value"] for r in db.fetch_all(conn, "SELECT key, value FROM meta")}
    return {"last_date": meta.get("last_date"), "signals_date": meta.get("signals_date"),
            "signals_errors": meta.get("signals_errors") or None,
            "eligible_count": int(meta["eligible_count"]) if meta.get("eligible_count") else None,
            "built_at": meta.get("built_at"),
            "scans": db.fetch_one(conn, "SELECT COUNT(*) AS n FROM saved_scans")["n"]}


def fields(conn, timeframe="daily"):
    schema = C.schema_from_conn(conn)
    if timeframe not in C.TIMEFRAMES:
        raise C.ScanError("unknown timeframe")
    out = []
    for name in sorted(schema.available(timeframe)):
        group = next((g for g, pred in GROUPS if pred(name)), "Other")
        out.append({"name": name, "group": group})
    return {"timeframe": timeframe, "ops": OPS, "fields": out}


# ---------------------------------------------------------------- ad-hoc scan
def preview(conn, definition, date=None, limit=300):
    comp = C.compile_scan(definition, C.schema_from_conn(conn))
    dates = C.available_dates(conn, comp)
    if not dates:
        raise C.ScanError("no data yet")
    d = date or dates[-1]
    if d not in dates:
        raise C.ScanError(f"no {comp.timeframe} bar for {d}")
    rows = C.execute(conn, comp, d, d, dates=dates)
    rows = [{k: _clean(v) for k, v in r.items()} for r in rows]
    return {"date": d, "timeframe": comp.timeframe, "count": len(rows),
            "columns": comp.select_cols, "rows": rows[:limit], "truncated": len(rows) > limit}


def compile_only(conn, definition):
    comp = C.compile_scan(definition, C.schema_from_conn(conn))
    return {"sql": comp.sql, "warm_bars": comp.warm_bars, "fields": comp.fields}


# ---------------------------------------------------------------- saved scans
def _public(scan):
    return {k: scan[k] for k in ("id", "name", "timeframe", "definition", "alert_enabled", "alert_mode",
                                 "last_run_at", "last_error", "created_at", "updated_at",
                                 "last_run_date", "last_hit_count") if k in scan}


def scans_list(conn):
    return [_public(s) for s in runner.list_scans(conn)]


def scan_get(conn, ref):
    return _public(runner.get_scan(conn, ref))


def scan_create(conn, payload):
    sid = runner.create_scan(conn, payload.get("name"), payload.get("definition"),
                             payload.get("alert_enabled", False), payload.get("alert_mode", "new"))
    run = None
    if payload.get("run_now", True):
        try:
            run = runner.run_scan(conn, sid)
        except Exception as exc:     # the scan is saved; the error is on the scan row
            run = {"error": str(exc)}
    return {"id": sid, "run": run}


def scan_update(conn, ref, payload):
    sid, reset = runner.update_scan(conn, ref, payload.get("name"), payload.get("definition"),
                                    payload.get("alert_enabled"), payload.get("alert_mode"))
    run = None
    if reset and payload.get("run_now", True):
        try:
            run = runner.run_scan(conn, sid)
        except Exception as exc:
            run = {"error": str(exc)}
    return {"id": sid, "history_reset": reset, "run": run}


def scan_delete(conn, ref):
    runner.delete_scan(conn, ref)
    return {"deleted": True}


def scan_run(conn, ref, mode="auto"):
    if mode not in ("auto", "backfill", "latest"):
        raise C.ScanError("mode must be auto, backfill or latest")
    return runner.run_scan(conn, ref, mode)


# ---------------------------------------------------------------- history
def scan_runs(conn, ref, limit=250):
    s = runner.get_scan(conn, ref)
    return {"scan": _public(s), "runs": history.runs(conn, s["id"])[:limit]}


def scan_results(conn, ref, run_date):
    s = runner.get_scan(conn, ref)
    chg = history.changes(conn, s["id"], run_date)
    rows = history.results_for(conn, s["id"], run_date)
    new = set(chg["new"])
    for r in rows:
        r["is_new"] = r["symbol"] in new
    return {"scan": _public(s), "run_date": run_date, "previous_date": chg["previous_date"],
            "rows": rows, "dropped": chg["dropped"]}


def scan_symbols(conn, ref):
    s = runner.get_scan(conn, ref)
    return {"scan": _public(s), "symbols": history.symbol_frequency(conn, s["id"])}


def scan_stats(conn, ref):
    s = runner.get_scan(conn, ref)
    return {"scan": _public(s), **stats.forward_returns(conn, s["id"])}


def symbol_scans(conn, symbol):
    return {"symbol": symbol.upper(), "hits": history.symbol_history(conn, symbol)}


# ---------------------------------------------------------------- charts
OVERLAYS = {"daily": ["ema_10", "ema_20", "sma_50", "sma_150", "sma_200"],
            "weekly": ["sma_10", "sma_30", "sma_40"], "monthly": ["sma_5", "sma_10"]}


def ohlc(conn, symbol, timeframe="daily", limit=500):
    if timeframe not in C.TIMEFRAMES:
        raise C.ScanError("unknown timeframe")
    cols = set(db.columns(conn, timeframe))
    over = [c for c in OVERLAYS[timeframe] if c in cols]
    sel = ", ".join(["date", "open", "high", "low", "close", "volume", *over])
    rows = db.fetch_all(conn, f"SELECT {sel} FROM {timeframe} WHERE symbol=? ORDER BY date DESC LIMIT ?",
                        (symbol.upper(), int(limit)))
    if not rows:
        raise KeyError(f"no {timeframe} data for {symbol}")
    rows.reverse()
    latest = db.fetch_one(conn, f"SELECT * FROM {timeframe} WHERE symbol=? ORDER BY date DESC LIMIT 1",
                          (symbol.upper(),))
    if timeframe == "daily" and db.table_exists(conn, "signals"):
        sig = db.fetch_one(conn, "SELECT * FROM signals WHERE symbol=? AND date=?",
                           (symbol.upper(), latest["date"]))
        latest.update({k: v for k, v in (sig or {}).items() if k not in ("date", "symbol")})
    return {
        "symbol": symbol.upper(), "timeframe": timeframe,
        "candles": [{"time": r["date"], "open": r["open"], "high": r["high"], "low": r["low"],
                     "close": r["close"]} for r in rows],
        "volume": [{"time": r["date"], "value": r["volume"],
                    "up": r["close"] >= r["open"]} for r in rows],
        "overlays": {c: [{"time": r["date"], "value": r[c]} for r in rows if r[c] is not None]
                     for c in over},
        "latest": {k: _clean(v) for k, v in latest.items()},
    }


# ---------------------------------------------------------------- presets / alerts
def presets_list(conn):
    have = {r["name"] for r in db.fetch_all(conn, "SELECT name FROM saved_scans")}
    return [{"name": p["name"], "description": p["description"], "definition": p["definition"],
             "installed": p["name"] in have} for p in presets.PRESETS]


def presets_install(conn, names=None):
    done, skipped = presets.install(conn, set(names) if names else None)
    return {"installed": done, "skipped": [{"name": n, "reason": r} for n, r in skipped]}


def alerts_test():
    from alerts import channels
    chans = channels.active_channels()
    if not chans:
        raise C.ScanError("no alert channel configured (see .env.example)")
    return {"channels": {c.name: c.send("✅ nse-screener test alert") for c in chans}}
