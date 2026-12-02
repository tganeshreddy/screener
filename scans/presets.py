"""Starter scans for Minervini, Qullamaggie and Stockbee styles.

They are *starting points*: thresholds are generic, tune them to your market
and taste (edit in the UI or via `python -m scans.cli add`). Install with
    python -m scans.cli presets install
"""


def c(left, op, right):
    return {"left": left, "op": op, "right": right}


PRESETS = [
    # ------------------------------------------------------------ Minervini
    {"name": "Minervini · Trend Template",
     "description": "All technical trend-template criteria (tt_pass) ranked by RS rating.",
     "definition": {"all": [c("tt_pass", "==", 1)], "sort": {"by": "rs_rating"}}},
    {"name": "Minervini · Template + VCP setup",
     "description": "Trend template stocks with a tight, contracting base just below the pivot.",
     "definition": {"all": [c("tt_pass", "==", 1), c("vcp_flag", "==", 1)],
                    "sort": {"by": "rs_rating"}}},
    {"name": "Minervini · VCP breakout on volume",
     "description": "Trend template + VCP base, closing above the pivot on 1.4x+ volume.",
     "definition": {"all": [c("tt_pass", "==", 1), c("vcp_breakout", "==", 1)],
                    "sort": {"by": "vol_ratio_20"}}},
    {"name": "Minervini · RS line at new high",
     "description": "Trend template stocks whose RS line (vs Nifty 500) just made a 52-week high.",
     "definition": {"all": [c("tt_pass", "==", 1), c("rs_line_high", "==", 1)],
                    "sort": {"by": "rs_rating"}}},
    # --------------------------------------------------------- Qullamaggie
    {"name": "Qullamaggie · Momentum leaders",
     "description": "Big 1/3/6-month movers with ADR >= 4% above the 50-day.",
     "definition": {"all": [
         {"any": [c("ret_21d", ">=", 25), c("ret_63d", ">=", 50), c("ret_126d", ">=", 100)]},
         c("adr_pct_20", ">=", 4), c("close", ">", "sma_50")], "sort": {"by": "ret_63d"}}},
    {"name": "Qullamaggie · Surfing the 10/20 EMA",
     "description": "Leaders riding rising 10/20 EMAs, not extended from the 10 EMA.",
     "definition": {"all": [
         c("ret_63d", ">=", 30), c("adr_pct_20", ">=", 4), c("ema_10", ">", "ema_20"),
         c("ema_20", ">", "sma_50"), c("days_above_ema20", ">=", 10),
         c("dist_ema10_atr", "between", [-0.5, 1.5])], "sort": {"by": "ret_63d"}}},
    {"name": "Qullamaggie · Tight flag after a run",
     "description": "Prior big run, now a tight 5-day range above rising EMAs (breakout candidates).",
     "definition": {"all": [
         c("ret_63d", ">=", 40), c("adr_pct_20", ">=", 4), c("close", ">", "ema_20"),
         c("ema_10", ">", "ema_20"), c("range_5d_pct", "<=", 8)], "sort": {"by": "ret_63d"}}},
    {"name": "Qullamaggie · 20-day breakout",
     "description": "Closes above the prior 20-day high on volume, strong close, high-ADR leader.",
     "definition": {"all": [
         c("brk_20", "==", 1), c("ret_63d", ">=", 30), c("adr_pct_20", ">=", 4),
         c("vol_ratio_20", ">=", 1.5), c("close_in_range", ">=", 0.6)],
         "sort": {"by": "vol_ratio_20"}}},
    # ------------------------------------------------------------ Stockbee
    {"name": "Stockbee · 4% breakout",
     "description": "Up 4%+, volume above yesterday and >= 100k shares.",
     "definition": {"all": [c("chg_1d", ">=", 4), c("vol_ratio_1d", ">", 1),
                            c("volume", ">=", 100000)], "sort": {"by": "chg_1d"}}},
    {"name": "Stockbee · Episodic pivot",
     "description": "Gap up 8%+ on 3x volume that holds the upper half of the day's range.",
     "definition": {"all": [c("gap_pct", ">=", 8), c("vol_ratio_20", ">=", 3),
                            c("close_in_range", ">=", 0.5), c("close", ">", "open")],
                    "sort": {"by": "vol_ratio_20"}}},
    {"name": "Stockbee · 20% in 5 days",
     "description": "Momentum burst: +20% over 5 sessions with rising volume.",
     "definition": {"all": [c("ret_5d", ">=", 20), c("vol_ratio_20", ">=", 1.5)],
                    "sort": {"by": "ret_5d"}}},
    # ------------------------------------------------------------- General
    {"name": "Breakout · 52-week high + RS line high",
     "description": "New 52-week closing high with the RS line also at a high.",
     "definition": {"all": [c("brk_52w", "==", 1), c("rs_line_high", "==", 1),
                            c("vol_ratio_20", ">=", 1.2)], "sort": {"by": "rs_rating"}}},
    {"name": "Weekly · 10-week high on volume",
     "description": "Weekly close above the prior 10-week high on 1.5x volume, above the 30-week SMA.",
     "definition": {"timeframe": "weekly", "all": [
         c("brk_10w", "==", 1), c("vol_ratio_10", ">=", 1.5), c("close", ">", "sma_30")],
         "sort": {"by": "ret_13w"}}},
    {"name": "Weekly · Stage 2 (30-week SMA rising)",
     "description": "Price above a rising 30-week SMA that is above the 40-week.",
     "definition": {"timeframe": "weekly", "all": [
         c("close", ">", "sma_30"), c("sma_30", ">", {"field": "sma_30", "lag": 4}),
         c("sma_30", ">", "sma_40")], "sort": {"by": "ret_26w"}}},
    {"name": "Monthly · 12-month breakout",
     "description": "Monthly close above the prior 12-month high with RSI > 60.",
     "definition": {"timeframe": "monthly", "all": [c("brk_12m", "==", 1), c("rsi_14", ">", 60)],
                    "sort": {"by": "ret_6m"}}},
]


def install(conn, names=None):
    """Insert presets whose name does not exist yet. Returns (installed, skipped_or_failed)."""
    from . import runner
    done, skipped = [], []
    for p in PRESETS:
        if names and p["name"] not in names:
            continue
        try:
            runner.create_scan(conn, p["name"], dict(p["definition"], description=p["description"]))
            done.append(p["name"])
        except Exception as exc:
            skipped.append((p["name"], str(exc)))
    return done, skipped
