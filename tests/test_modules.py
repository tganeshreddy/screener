"""Unit tests for detectors, scans, alerts, scheduler.  python -m unittest tests.test_modules"""
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

os.environ.update(NSE_NO_DOTENV="1", NSE_SOURCE="synthetic", DB_PATH=os.path.join(tempfile.mkdtemp(), "m.db"))

from core import config as _cfg
if str(_cfg.DB_PATH) != os.environ["DB_PATH"]:
    raise RuntimeError("test files must run in separate processes (they use separate temp DBs): "
                       "use `python -m tests.run_all`")

import numpy as np
import pandas as pd

from alerts import channels, format as afmt, send
from core import config, db
from detectors import run as drun, streaks, tightness, vcp
from ops import scheduler
from scans import compiler as C, history, presets, runner, stats
from worker import data_source, run_nightly


def setUpModule():
    assert run_nightly.main([]) == 0
    assert drun.main([]) == 0


def conn():
    return db.connect()


# --------------------------------------------------------------------------- detectors
def make_base(final_close, final_vol, h3_bar=42):
    """61 bars: three 20-bar segments with shrinking depth (30% -> 18% -> 8%) then 'today'."""
    n = 61
    idx = pd.bdate_range("2025-01-01", periods=n)
    h, l = np.full(n, 90.0), np.full(n, 90.0)
    for k, (hi, lo) in enumerate(((100, 70), (98, 80.5), (96, 88.5))):
        s = k * 20
        h[s:s + 20], l[s:s + 20] = hi * 0.97, lo * 1.03       # filler bars inside the range
        h[s + 2 + (2 if k == 2 else 0)], l[s + 6] = hi, lo    # the extremes
    c = (h + l) / 2
    v = np.full(n, 1000.0); v[-13:-1] = 400.0                  # volume dries up before today
    h[-1], l[-1], c[-1], v[-1] = final_close + 1, final_close - 1, final_close, final_vol
    df = lambda a: pd.DataFrame({"X": a}, index=idx)
    return {"high": df(h), "low": df(l), "close": df(c), "volume": df(v)}


class DetectorTests(unittest.TestCase):
    def test_vcp_setup_flag(self):
        out = vcp.compute(make_base(final_close=93.0, final_vol=300.0))
        last = {k: v["X"].iloc[-1] for k, v in out.items()}
        self.assertEqual(last["contractions"], 2)
        self.assertLess(last["vcp_d3"], last["vcp_d2"]); self.assertLess(last["vcp_d2"], last["vcp_d1"])
        self.assertAlmostEqual(last["pivot_price"], 96.0)
        self.assertEqual(last["vcp_flag"], 1); self.assertEqual(last["vcp_breakout"], 0)

    def test_vcp_breakout_needs_volume(self):
        yes = vcp.compute(make_base(final_close=97.5, final_vol=3000.0))
        no = vcp.compute(make_base(final_close=97.5, final_vol=500.0))
        self.assertEqual(yes["vcp_breakout"]["X"].iloc[-1], 1)
        self.assertEqual(yes["vcp_flag"]["X"].iloc[-1], 0)          # above pivot: no longer a "setup"
        self.assertEqual(no["vcp_breakout"]["X"].iloc[-1], 0)

    def test_vcp_rejects_expanding_ranges(self):
        w = make_base(93.0, 300.0)
        w["high"].iloc[:20] = 91.0; w["low"].iloc[:20] = 89.0       # old segment tighter than newer ones
        self.assertEqual(vcp.compute(w)["vcp_flag"]["X"].iloc[-1], 0)

    def test_tightness_and_streaks(self):
        idx = pd.bdate_range("2025-01-01", periods=30)
        loud = np.where(np.arange(20) % 2 == 1, 103.0, 100.0)               # +/-3% swings
        c = pd.DataFrame({"X": np.r_[loud, 103 + np.arange(10) * 0.3]}, index=idx)
        w = {"high": c * 1.005, "low": c * 0.995, "close": c, "ema_10": c.ewm(span=10).mean(),
             "ema_20": c.ewm(span=20).mean(), "sma_50": c * 0.9}
        t = tightness.compute(w)
        self.assertLess(t["range_5d_pct"]["X"].iloc[-1], 3)
        self.assertEqual(t["tight_close_days"]["X"].iloc[-1], 10)   # last 10 closes move < 1.5%
        s = streaks.compute(w)
        self.assertGreaterEqual(s["days_above_ema10"]["X"].iloc[-1], 10)
        self.assertEqual(s["days_above_sma50"]["X"].iloc[-1], 30)

    def test_failed_detector_is_isolated(self):
        class Boom:
            NEEDS = ["close"]
            @staticmethod
            def compute(w): raise RuntimeError("boom")
        drun.DETECTORS["boom"] = Boom
        try:
            wide = drun.load_wide(conn(), drun.BASE_NEEDS)
            res, err = drun.run_detectors(wide)
            self.assertIn("boom", err); self.assertIn("vcp", res)
        finally:
            del drun.DETECTORS["boom"]


# --------------------------------------------------------------------------- compiler
class CompilerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = conn(); cls.schema = C.schema_from_conn(cls.c)

    def run_def(self, d, date=None):
        comp = C.compile_scan(d, self.schema)
        dates = C.available_dates(self.c, comp)
        date = date or dates[-1]
        return C.execute(self.c, comp, date, date, dates=dates), comp

    def daily(self):
        df = pd.read_sql("SELECT * FROM daily", self.c)
        return df.sort_values(["symbol", "date"])

    def test_matches_pandas_golden(self):
        df = self.daily(); g = df.groupby("symbol")
        df["hh"] = g["high"].transform(lambda x: x.shift(1).rolling(20).max())
        df["sma50_prev"] = g["sma_50"].shift(1); df["c_prev"] = g["close"].shift(1)
        last = df["date"].max()
        d = {"all": [{"left": "close", "op": ">", "right": {"agg": "max", "field": "high", "n": 20, "lag": 1}},
                     {"left": "close", "op": "crosses_above", "right": "sma_50"},
                     {"left": "volume", "op": ">", "right": {"mul": [1.0, "vol_avg_20"]}}]}
        dates = sorted(df["date"].unique())[-120:]
        comp = C.compile_scan(d, self.schema)
        got = {(r["date"], r["symbol"]) for r in C.execute(self.c, comp, dates[0], dates[-1])}
        m = df[(df.close > df.hh) & (df.close > df.sma_50) & (df.c_prev <= df.sma50_prev)
               & (df.volume > df.vol_avg_20) & df.date.isin(dates)]
        self.assertEqual(got, set(zip(m.date, m.symbol)))
        self.assertGreater(len(got), 0)

    def test_between_not_any_and_lag(self):
        df = self.daily(); last = df["date"].max(); today = df[df.date == last].set_index("symbol")
        rows, _ = self.run_def({"all": [{"left": "rsi_14", "op": "between", "right": [40, 60]},
                                        {"not": {"left": "tt_pass", "op": "==", "right": 1}}]})
        want = today[today.rsi_14.between(40, 60) & (today.tt_pass == 0)].index
        self.assertEqual({r["symbol"] for r in rows}, set(want))
        rows, _ = self.run_def({"any": [{"left": "rs_rating", "op": ">=", "right": 95}, {"left": "rs_rating", "op": "<=", "right": 3}]})
        self.assertEqual({r["symbol"] for r in rows}, set(today[(today.rs_rating >= 95) | (today.rs_rating <= 3)].index))
        prev = df.groupby("symbol")["close"].shift(1); df["prev"] = prev
        rows, _ = self.run_def({"all": [{"left": "close", "op": ">", "right": {"field": "close", "lag": 1}}]})
        want = df[(df.date == last) & (df.close > df.prev)].symbol
        self.assertEqual({r["symbol"] for r in rows}, set(want))

    def test_signals_join_and_sort_limit(self):
        rows, comp = self.run_def({"all": [{"left": "contractions", "op": ">=", "right": 1}],
                                   "sort": {"by": "rs_rating", "dir": "desc"}, "limit": 5})
        self.assertTrue(comp.uses_signals)
        self.assertLessEqual(len(rows), 5)
        rs = [r["rs_rating"] for r in rows]; self.assertEqual(rs, sorted(rs, reverse=True))

    def test_weekly_uses_complete_bars_only(self):
        comp = C.compile_scan({"timeframe": "weekly", "all": [{"left": "close", "op": ">", "right": 0}]}, self.schema)
        dates = C.available_dates(self.c, comp)
        incomplete = [r[0] for r in self.c.execute("SELECT date FROM weekly WHERE is_complete=0")]
        self.assertFalse(set(incomplete) & set(dates))
        comp2 = C.compile_scan({"timeframe": "weekly", "include_incomplete": True,
                                "all": [{"left": "close", "op": ">", "right": 0}]}, self.schema)
        self.assertGreaterEqual(len(C.available_dates(self.c, comp2)), len(dates))

    def test_rejects_bad_definitions(self):
        bad = [
            {}, {"all": []}, {"all": [{"left": "close", "op": ">"}]},
            {"all": [{"left": "nope", "op": ">", "right": 1}]},
            {"all": [{"left": "close", "op": "LIKE", "right": 1}]},
            {"all": [{"left": "close", "op": ">", "right": True}]},
            {"all": [{"left": "close", "op": ">", "right": float("nan")}]},
            {"all": [{"left": "close", "op": ">", "right": {"agg": "max", "field": "high", "n": 9999}}]},
            {"all": [{"left": "close", "op": ">", "right": {"field": "high", "lag": -1}}]},
            {"all": [{"left": "close", "op": ">", "right": {"drop": "x"}}]},
            {"all": [{"left": "close", "op": "between", "right": [1]}]},
            {"all": [{"left": "close", "op": ">", "right": 1}], "timeframe": "hourly"},
            {"all": [{"left": "close", "op": ">", "right": 1}], "limit": 0},
            {"all": [{"left": "close", "op": ">", "right": 1}], "sort": {"by": "close", "dir": "sideways"}},
            {"all": [{"left": "close", "op": ">", "right": 1}], "extra": 1},
            {"all": [{"left": "close", "op": ">", "right": 1}], "any": []},
            {"all": [{"left": "date", "op": ">", "right": 1}]},                    # not a data column
            {"timeframe": "weekly", "all": [{"left": "vcp_flag", "op": "==", "right": 1}]},  # signals are daily only
        ]
        for d in bad:
            with self.assertRaises(C.ScanError, msg=str(d)):
                C.compile_scan(d, self.schema)

    def test_injection_strings_never_reach_sql(self):
        evil = ["close; DROP TABLE daily;--", "close) OR (1=1", "x' OR '1'='1", "close UNION SELECT 1"]
        for e in evil:
            for d in ({"all": [{"left": e, "op": ">", "right": 1}]},
                      {"all": [{"left": "close", "op": ">", "right": e}]},
                      {"all": [{"left": "close", "op": ">", "right": 1}], "sort": {"by": e}}):
                with self.assertRaises(C.ScanError):
                    C.compile_scan(d, self.schema)
        self.assertTrue(db.table_exists(self.c, "daily"))

    def test_all_presets_compile(self):
        for p in presets.PRESETS:
            C.compile_scan(p["definition"], self.schema)


# --------------------------------------------------------------------------- runner / history
class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.c = conn()
        for s in runner.list_scans(self.c):
            runner.delete_scan(self.c, s["id"])

    D = {"all": [{"left": "rs_rating", "op": ">=", "right": 85}], "sort": {"by": "rs_rating"}}

    def test_lifecycle_backfill_reset_delete(self):
        sid = runner.create_scan(self.c, "t1", self.D)
        with self.assertRaises(C.ScanError): runner.create_scan(self.c, "t1", self.D)       # duplicate
        r = runner.run_scan(self.c, sid)
        self.assertGreater(r["dates_run"], 100)                                             # backfilled
        n_runs = self.c.execute("SELECT COUNT(*) FROM scan_runs WHERE scan_id=?", (sid,)).fetchone()[0]
        self.assertEqual(runner.run_scan(self.c, sid)["dates_run"], 0)                      # idempotent
        # simulate "a new day arrived": drop the last run, auto mode recomputes just that one
        last = self.c.execute("SELECT MAX(run_date) FROM scan_runs WHERE scan_id=?", (sid,)).fetchone()[0]
        self.c.execute("DELETE FROM scan_results WHERE scan_id=? AND run_date=?", (sid, last))
        self.c.execute("DELETE FROM scan_runs WHERE scan_id=? AND run_date=?", (sid, last))
        self.assertEqual(runner.run_scan(self.c, sid)["dates_run"], 1)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM scan_runs WHERE scan_id=?", (sid,)).fetchone()[0], n_runs)
        _, reset = runner.update_scan(self.c, sid, alert_enabled=True)
        self.assertFalse(reset)
        _, reset = runner.update_scan(self.c, sid, definition={"all": [{"left": "rs_rating", "op": ">=", "right": 60}]})
        self.assertTrue(reset)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM scan_runs WHERE scan_id=?", (sid,)).fetchone()[0], 0)
        runner.delete_scan(self.c, sid)
        with self.assertRaises(KeyError): runner.get_scan(self.c, sid)

    def test_broken_scan_does_not_stop_others(self):
        good = runner.create_scan(self.c, "good", self.D)
        bad = runner.create_scan(self.c, "bad", self.D)
        bad_def = '{"all":[{"left":"gone_column","op":">","right":1}]}'
        self.c.execute("UPDATE saved_scans SET definition_json=? WHERE id=?", (bad_def, bad))
        res = {r["name"]: r for r in runner.run_all(self.c)}
        self.assertIsNone(res["good"]["error"]); self.assertIn("gone_column", res["bad"]["error"])
        self.assertIn("gone_column", runner.get_scan(self.c, bad)["last_error"])
        self.assertGreater(self.c.execute("SELECT COUNT(*) FROM scan_runs WHERE scan_id=?", (good,)).fetchone()[0], 0)

    def test_history_changes_frequency_stats(self):
        sid = runner.create_scan(self.c, "h", self.D); runner.run_scan(self.c, sid)
        runs = history.runs(self.c, sid)
        self.assertEqual([r["run_date"] for r in runs], sorted((r["run_date"] for r in runs), reverse=True))
        d = runs[0]["run_date"]; ch = history.changes(self.c, sid, d)
        cur = {r["symbol"] for r in history.results_for(self.c, sid, d)}
        prev = {r["symbol"] for r in history.results_for(self.c, sid, ch["previous_date"])}
        self.assertEqual(set(ch["new"]), cur - prev); self.assertEqual(set(ch["dropped"]), prev - cur)
        self.assertEqual(runs[0]["new_count"], len(ch["new"]))
        freq = history.symbol_frequency(self.c, sid)
        self.assertEqual(sum(f["days_hit"] for f in freq),
                         self.c.execute("SELECT COUNT(*) FROM scan_results WHERE scan_id=?", (sid,)).fetchone()[0])
        st = stats.forward_returns(self.c, sid)
        self.assertEqual(set(st["horizons"]), {1, 5, 10, 20}); self.assertGreater(st["horizons"][5]["n"], 100)
        self.assertEqual(history.symbol_history(self.c, freq[0]["symbol"])[0]["name"], "h")


# --------------------------------------------------------------------------- alerts / scheduler
class AlertTests(unittest.TestCase):
    def test_format_escapes_links_and_splits(self):
        rows = [{"symbol": "M&M", "close": 2500.5, "snapshot": {"chg_1d": 2.5, "rs_rating": 91.0, "vol_ratio_20": 1.8}}]
        msg = afmt.build_messages("A <b>&</b> scan", "2026-11-27", rows, ["M&M"], ["X"], 1, "new")[0]
        self.assertIn("A &lt;b&gt;&amp;&lt;/b&gt; scan", msg)          # scan name escaped
        self.assertIn("NSE%3AM_M", msg); self.assertIn(">M&amp;M</a>", msg)
        self.assertIn("2,500.50", msg); self.assertIn("+2.5%", msg); self.assertIn("RS 91", msg)
        self.assertIn("↘ dropped: X", msg)
        many = [{"symbol": f"SYM{i:04d}", "close": 1.0, "snapshot": {}} for i in range(500)]
        msgs = afmt.build_messages("big", "2026-11-27", many, [r["symbol"] for r in many], [], 500, "new", max_symbols=500)
        self.assertGreater(len(msgs), 1); self.assertTrue(all(len(m) <= 4096 for m in msgs))
        self.assertEqual(sum(m.count(">SYM") for m in msgs), 500)

    def test_no_message_when_nothing_new(self):
        c = conn()
        for s in runner.list_scans(c): runner.delete_scan(c, s["id"])
        sid = runner.create_scan(c, "same", {"all": [{"left": "close", "op": ">", "right": 0}]}, alert_enabled=True)
        runner.run_scan(c, sid)
        scan = runner.get_scan(c, sid)
        last = c.execute("SELECT * FROM scan_runs WHERE scan_id=? ORDER BY run_date DESC LIMIT 1", (sid,)).fetchone()
        run = db.fetch_one(c, "SELECT * FROM scan_runs WHERE scan_id=? ORDER BY run_date DESC LIMIT 1", (sid,))
        self.assertEqual(send.messages_for(c, scan, run)[0], [])        # same stocks as yesterday -> silent
        scan["alert_mode"] = "all"
        self.assertTrue(send.messages_for(c, scan, run)[0])

    def test_channel_failure_never_raises(self):
        orig = channels._post
        channels._post = lambda *a, **k: (_ for _ in ()).throw(OSError("down"))
        config.TELEGRAM_BOT_TOKEN, config.TELEGRAM_CHAT_ID, config.NTFY_URL = "t", "c", "http://x"
        try:
            self.assertFalse(channels.Telegram().send("hi")); self.assertFalse(channels.Ntfy().send("hi"))
        finally:
            channels._post = orig; config.TELEGRAM_BOT_TOKEN = config.TELEGRAM_CHAT_ID = config.NTFY_URL = ""

    def test_console_survives_cp1252_stdout(self):
        """Regression: Windows piped consoles are cp1252 and cannot print the alert emoji."""
        import io, sys
        buf = io.BytesIO()
        wrapper = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
        old, sys.stdout = sys.stdout, wrapper
        try:
            ok = channels.Console().send("🔔 <b>Scan</b> ₹100")
            wrapper.flush()
            data = buf.getvalue()                     # read before the wrapper is released
        finally:
            sys.stdout = old
        self.assertTrue(ok)
        self.assertIn(b"Scan", data)

    def test_telegram_http_errors_are_explained_and_token_not_logged(self):
        import io, urllib.error
        orig = channels._post
        def boom(url, data, headers=None, timeout=20):
            raise urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(b'{"description":"chat not found"}'))
        channels._post = boom
        config.TELEGRAM_BOT_TOKEN, config.TELEGRAM_CHAT_ID = "SECRET-TOKEN", "1"
        try:
            with self.assertLogs("alerts", level="WARNING") as cm:
                self.assertFalse(channels.Telegram().send("hi"))
        finally:
            channels._post = orig; config.TELEGRAM_BOT_TOKEN = config.TELEGRAM_CHAT_ID = ""
        out = " ".join(cm.output)
        self.assertIn("chat not found", out); self.assertIn("TELEGRAM_CHAT_ID", out)
        self.assertNotIn("SECRET-TOKEN", out)

    def test_not_configured_names_the_missing_setting(self):
        config.TELEGRAM_BOT_TOKEN, config.TELEGRAM_CHAT_ID = "tok", ""
        config.ALERT_CHANNELS = ["telegram"]
        try:
            with self.assertLogs("alerts", level="WARNING") as cm:
                self.assertEqual(channels.active_channels(), [])
        finally:
            config.TELEGRAM_BOT_TOKEN = config.TELEGRAM_CHAT_ID = ""
        self.assertIn("TELEGRAM_CHAT_ID", " ".join(cm.output)); self.assertNotIn("TELEGRAM_BOT_TOKEN", " ".join(cm.output))

    def test_ntfy_strips_html(self):
        got = []
        orig = channels._post; channels._post = lambda url, data, headers=None, timeout=20: got.append(data.decode())
        config.NTFY_URL = "http://ntfy/x"
        try:
            channels.Ntfy().send('🔔 <b>Scan</b>\n<a href="http://t">A&amp;B</a>  1.0')
        finally:
            channels._post = orig; config.NTFY_URL = ""
        self.assertEqual(got[0], "🔔 Scan\nA&B  1.0")


class BackupTests(unittest.TestCase):
    def test_export_restore_roundtrip(self):
        from ops import backup
        c = conn()
        for s in runner.list_scans(c): runner.delete_scan(c, s["id"])
        sid = runner.create_scan(c, "keep-me", {"all": [{"left": "rs_rating", "op": ">=", "right": 90}]}, alert_enabled=True)
        runner.run_scan(c, sid)
        c.execute("UPDATE symbols SET industry='Chemicals' WHERE symbol='SYN001'")
        before = [c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in backup.USER_TABLES]
        out = backup.export(os.path.join(tempfile.mkdtemp(), "bk.db"))
        runner.delete_scan(c, sid); c.execute("UPDATE symbols SET industry=NULL")
        backup.restore(out)
        after = [c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in backup.USER_TABLES]
        self.assertEqual(before, after)
        self.assertEqual(runner.get_scan(c, "keep-me")["alert_enabled"], 1)
        self.assertEqual(c.execute("SELECT industry FROM symbols WHERE symbol='SYN001'").fetchone()[0], "Chemicals")


class NumericDtypeTests(unittest.TestCase):
    """Regression: a loader returning volume as object/str made the worker store TEXT and VCP crash."""

    def long_frame(self, volume):
        df, _ = data_source._synthetic(n_symbols=3, years=1)
        df = df[df.symbol.str.startswith("SYN")].copy()
        df["volume"] = volume(df["volume"])
        return df

    def test_to_panels_coerces_object_and_string_columns(self):
        for conv in (lambda v: v.astype(int).astype(object),
                     lambda v: v.astype(int).astype(str),
                     lambda v: v.astype("Int64")):
            panels, _ = data_source.to_panels(self.long_frame(conv))
            self.assertEqual(str(panels["volume"].dtypes.iloc[0]), "float64")
            self.assertGreater(panels["volume"].iloc[-1].sum(), 0)

    def test_unparseable_values_become_null_not_text(self):
        panels, _ = data_source.to_panels(self.long_frame(lambda v: v.astype(int).astype(str).where(pd.Series(v.index % 50 != 0, index=v.index), "n/a")))
        self.assertEqual(str(panels["volume"].dtypes.iloc[0]), "float64")
        self.assertTrue(panels["volume"].isna().to_numpy().any())

    def test_table_writer_refuses_text_data_columns(self):
        from core import tables
        bad = pd.DataFrame({"date": ["2026-01-01"], "symbol": ["A"], "volume": ["12"]})
        with self.assertRaises(ValueError):
            tables.rebuild_table(sqlite3.connect(":memory:"), "daily", bad)

    def test_wide_to_long_coerces_object_arrays(self):
        from core import tables
        idx = pd.bdate_range("2026-01-01", periods=3)
        wide = {"close": pd.DataFrame({"A": [1.0, 2.0, 3.0]}, index=idx),
                "volume": pd.DataFrame({"A": ["10", "20", "x"]}, index=idx, dtype=object)}
        out = tables.wide_to_long(wide, 3)
        self.assertEqual(str(out["volume"].dtype), "float64")
        self.assertTrue(out["volume"].isna().iloc[2])

    def test_detectors_tolerate_legacy_text_columns(self):
        c = sqlite3.connect(":memory:")
        c.execute("CREATE TABLE daily(date TEXT, symbol TEXT, high TEXT, low TEXT, close TEXT, volume TEXT, "
                  "ema_10 REAL, ema_20 REAL, sma_50 REAL)")
        c.executemany("INSERT INTO daily VALUES(?,?,?,?,?,?,?,?,?)",
                      [(f"2026-01-{d:02d}", "A", "11", "9", "10", "1000", 10.0, 10.0, 10.0) for d in range(1, 20)])
        wide = drun.load_wide(c, drun.BASE_NEEDS)
        self.assertTrue(all(str(f.dtypes.iloc[0]) == "float64" for f in wide.values()))
        res, err = drun.run_detectors(wide)
        self.assertEqual(err, {}); self.assertIn("vcp", res)

    def test_end_to_end_with_object_volume_then_doctor(self):
        """The exact failure seen on real data, through worker -> detectors -> doctor."""
        import subprocess, sys
        tmpdb = os.path.join(tempfile.mkdtemp(), "obj.db")
        code = ("import sys; sys.path.insert(0, '.')\n"
                "from worker import data_source, run_nightly\n"
                "orig = data_source._synthetic\n"
                "def f(*a, **k):\n"
                "    df, idx = orig(*a, **k); df['volume'] = df['volume'].astype(int).astype(object); return df, idx\n"
                "data_source._synthetic = f\n"
                "from detectors import run as d\n"
                "from ops import doctor\n"
                "assert run_nightly.main([]) == 0\n"
                "assert d.main([]) == 0, 'detectors failed'\n"
                "assert doctor.main() == 0, 'doctor found problems'\n")
        env = dict(os.environ, DB_PATH=tmpdb, NSE_SOURCE="synthetic", PYTHONUTF8="1")
        res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", env=env, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.assertEqual(res.returncode, 0, (res.stdout + res.stderr)[-1500:])
        c = sqlite3.connect(tmpdb)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM daily WHERE typeof(volume)='text'").fetchone()[0], 0)

    def test_doctor_flags_text_columns(self):
        from ops import doctor
        import io, contextlib
        path = os.path.join(tempfile.mkdtemp(), "bad.db")
        c = db.connect(__import__("pathlib").Path(path))
        c.execute("INSERT INTO meta VALUES('last_date','2026-01-02')")
        for t in ("daily", "weekly", "monthly"):
            c.execute(f"CREATE TABLE {t}(date TEXT, symbol TEXT, volume TEXT)")
            c.execute(f"INSERT INTO {t} VALUES('2026-01-02','A','123')")
        c.close()
        old, config.DB_PATH = config.DB_PATH, __import__("pathlib").Path(path)
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = doctor.main()
        finally:
            config.DB_PATH = old
        self.assertEqual(rc, 1); self.assertIn("stored as TEXT", buf.getvalue())


class ExplainTests(unittest.TestCase):
    """ops.explain must agree with the stored tt_pass / vcp_flag / vcp_breakout on every row we sample."""

    def test_agrees_with_stored_flags(self):
        from ops import explain
        c = conn()
        rows = c.execute("SELECT symbol, date FROM daily WHERE date IN (SELECT date FROM daily ORDER BY date DESC LIMIT 1) "
                         "OR (date >= (SELECT MAX(date) FROM daily) AND 1) LIMIT 400").fetchall()
        rows += c.execute("SELECT d.symbol, d.date FROM daily d JOIN signals s USING(symbol, date) "
                          "WHERE s.vcp_flag=1 OR s.vcp_breakout=1 OR d.tt_pass=1 ORDER BY RANDOM() LIMIT 300").fetchall()
        self.assertGreater(len(rows), 50)
        flagged = 0
        for sym, date in rows:
            r = explain.evaluate(c, sym, date)
            self.assertEqual(int(r["tt_ok"]), r["tt_stored"], (sym, date, "tt"))
            self.assertEqual(int(r["vcp_setup"]), r["vcp_flag_stored"], (sym, date, "vcp_flag"))
            self.assertEqual(int(r["vcp_breakout"]), r["vcp_breakout_stored"], (sym, date, "vcp_breakout"))
            flagged += r["tt_ok"] + r["vcp_setup"] + r["vcp_breakout"]
        self.assertGreater(flagged, 0)

    def test_cli_output_and_unknown_symbol(self):
        from ops import explain
        import io, contextlib
        sym, date = conn().execute("SELECT symbol, date FROM daily WHERE tt_pass=1 LIMIT 1").fetchone()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(explain.main([sym, "--date", date]), 0)
        out = buf.getvalue()
        self.assertIn("Minervini trend template", out); self.assertIn("trend template: PASS", out)
        self.assertIn("VCP setup (price just under pivot)", out)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(explain.main(["NOPE"]), 1)


class DotenvTests(unittest.TestCase):
    def write(self, text):
        d = tempfile.mkdtemp(); f = os.path.join(d, ".env")
        open(f, "w", encoding="utf-8").write(text)
        from pathlib import Path
        return Path(f)

    def test_parses_and_never_overrides(self):
        keys = ["T_A", "T_B", "T_C", "T_D", "T_E", "T_F", "T_KEEP"]
        for k in keys: os.environ.pop(k, None)
        os.environ["T_KEEP"] = "from-shell"
        env = self.write('\ufeff# comment\n\nT_A=plain\nT_B = "quoted value"\nexport T_C=\'single\'\n'
                         'T_D=C:\\Users\\me\\data\\x.db\nT_E=BEES|ETF   # trailing note\nT_F=\nT_KEEP=from-file\nnonsense line\n')
        old = os.environ.pop("NSE_NO_DOTENV")
        try:
            n = config.load_dotenv(env)
        finally:
            os.environ["NSE_NO_DOTENV"] = old
        try:
            self.assertEqual(n, 6)
            self.assertEqual([os.environ[k] for k in keys[:6]],
                             ["plain", "quoted value", "single", "C:\\Users\\me\\data\\x.db", "BEES|ETF", ""])
            self.assertEqual(os.environ["T_KEEP"], "from-shell")          # real environment wins
        finally:
            for k in keys: os.environ.pop(k, None)

    def test_last_duplicate_wins(self):
        os.environ.pop("T_DUP", None)
        env = self.write("T_DUP=\nT_DUP=filled-in-later\n")
        old = os.environ.pop("NSE_NO_DOTENV")
        try:
            config.load_dotenv(env)
        finally:
            os.environ["NSE_NO_DOTENV"] = old
        try:
            self.assertEqual(os.environ["T_DUP"], "filled-in-later")
        finally:
            os.environ.pop("T_DUP", None)

    def test_env_report_flags_txt_extension(self):
        from pathlib import Path
        d = Path(tempfile.mkdtemp()); (d / ".env.txt").write_text("X=1")
        old = (config.DOTENV_PATH, config.ROOT)
        config.DOTENV_PATH, config.ROOT = d / ".env", d
        try:
            text = " | ".join(config.env_report())
        finally:
            config.DOTENV_PATH, config.ROOT = old
        self.assertIn("NOT FOUND", text); self.assertIn(".env.txt", text); self.assertIn("rename", text)

    def test_disabled_flag_and_missing_file(self):
        os.environ.pop("T_X", None)
        self.assertEqual(config.load_dotenv(self.write("T_X=1\n")), 0)   # NSE_NO_DOTENV is set in tests
        from pathlib import Path
        self.assertEqual(config.load_dotenv(Path("/nonexistent/.env")), 0)
        self.assertNotIn("T_X", os.environ)


class EmptyScansTests(unittest.TestCase):
    def test_doctor_and_run_say_so_when_no_scans(self):
        from ops import doctor
        from scans import run as srun
        import io, contextlib
        c = conn()
        for s in runner.list_scans(c): runner.delete_scan(c, s["id"])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            doctor.main()
        out = buf.getvalue()
        self.assertIn("no saved scans in THIS database", out); self.assertIn(str(config.DB_PATH.resolve()), out)
        with self.assertLogs("scans", level="WARNING") as cm:
            self.assertEqual(srun.main([]), 0)
        self.assertTrue(any("presets install" in m for m in cm.output))


class SchedulerTests(unittest.TestCase):
    def test_due_slot(self):
        I = ZoneInfo("Asia/Kolkata")
        at = lambda s: datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=I)
        self.assertIsNone(scheduler.due_slot(at("2026-11-30 18:29"), set()))
        self.assertEqual(scheduler.due_slot(at("2026-11-30 18:31"), set()), "18:30")
        self.assertIsNone(scheduler.due_slot(at("2026-11-30 18:31"), {"2026-11-30:18:30"}))
        self.assertEqual(scheduler.due_slot(at("2026-11-30 21:00"), {"2026-11-30:18:30"}), "20:30")
        self.assertIsNone(scheduler.due_slot(at("2026-12-05 18:31"), set()))      # Saturday
        self.assertIsNone(scheduler.due_slot(at("2026-11-30 23:50"), set()))      # window over


if __name__ == "__main__":
    unittest.main(verbosity=2)
