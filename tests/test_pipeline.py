import os
import sqlite3
import tempfile
import unittest

os.environ["NSE_NO_DOTENV"] = "1"
os.environ["NSE_SOURCE"] = "synthetic"
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")

from core import config as _cfg
if str(_cfg.DB_PATH) != os.environ["DB_PATH"]:
    raise RuntimeError("test files must run in separate processes (they use separate temp DBs): "
                       "use `python -m tests.run_all`")

import numpy as np
import pandas as pd

from core import config
from worker import data_source, indicators, resample, rs, run_nightly


def wide(n=400, k=5, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2024-01-01", periods=n)
    c = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0.0005, 0.015, (n, k)), 0)),
                     index=idx, columns=list("ABCDE"))
    h, l = c * 1.01, c * 0.99
    v = pd.DataFrame(rng.uniform(1e5, 1e6, (n, k)), index=idx, columns=c.columns)
    return dict(open=c.shift(1).fillna(c), high=h, low=l, close=c, volume=v,
                turnover=c * v, deliv_pct=v * 0 + 50)


class IndicatorTests(unittest.TestCase):
    def setUp(self):
        self.p = wide()
        self.f = indicators.compute_daily(self.p, None)

    def test_sma_matches_manual(self):
        c = self.p["close"]
        self.assertAlmostEqual(self.f["sma_50"]["A"].iloc[-1], c["A"].iloc[-50:].mean())

    def test_rsi_bounds_and_atr_positive(self):
        rsi_v, atr_v = self.f["rsi_14"].stack().dropna(), self.f["atr_14"].stack().dropna()
        self.assertGreater(len(rsi_v), 1000)
        self.assertTrue(rsi_v.between(0, 100).all())
        self.assertTrue((atr_v > 0).all())

    def test_breakout_uses_prior_high_only(self):
        c, h = self.p["close"], self.p["high"]
        expect = c["B"].iloc[-1] > h["B"].iloc[-21:-1].max()
        self.assertEqual(bool(self.f["brk_20"]["B"].iloc[-1]), bool(expect))

    def test_ret_and_vol_ratio(self):
        c, v = self.p["close"], self.p["volume"]
        self.assertAlmostEqual(self.f["ret_63d"]["C"].iloc[-1],
                               (c["C"].iloc[-1] / c["C"].iloc[-64] - 1) * 100)
        self.assertAlmostEqual(self.f["vol_ratio_20"]["C"].iloc[-1],
                               v["C"].iloc[-1] / v["C"].iloc[-21:-1].mean())

    def test_streak(self):
        s = indicators.streak(pd.DataFrame({"x": [True, True, False, True, True, True]}))
        self.assertEqual(s["x"].tolist(), [1, 2, 0, 1, 2, 3])

    def test_rs_rating_range_and_order(self):
        r = self.f["rs_rating"].iloc[-1]
        self.assertTrue(r.between(1, 99).all())
        raw = self.f["rs_raw"].iloc[-1]
        self.assertEqual(r.idxmax(), raw.idxmax())

    def test_rs_needs_history(self):
        self.assertTrue(self.f["rs_rating"].iloc[:100].isna().all().all())

    def test_gap_bridging_keeps_windows_alive(self):
        p = {k: v.copy() for k, v in self.p.items()}
        for k in ("open", "high", "low", "close", "volume", "turnover"):
            p[k].iloc[-3:-1, 0] = np.nan          # 2-day halt in A
        out = indicators.bridge_gaps(p, 5)
        self.assertTrue(out["close"]["A"].notna().all())
        self.assertEqual(out["volume"]["A"].iloc[-2], 0)
        self.assertTrue(np.isfinite(indicators.compute_daily(out)["sma_50"]["A"].iloc[-1]))


class ResampleTests(unittest.TestCase):
    def test_weekly_ohlcv_and_completeness(self):
        p = wide(n=30)
        last = p["close"].index[-1]              # a Friday? force a known mid-week end
        p = {k: v.iloc[:-(last.weekday() + 3) % 5 or None] for k, v in p.items()}
        end = p["close"].index[-1]
        wk, comp = resample.resample_panels(p, "W-FRI", today=end)
        # last bar OHLCV equals manual aggregate of that calendar week
        week = p["close"].loc[end - pd.Timedelta(days=end.weekday()):end]
        self.assertAlmostEqual(wk["close"]["A"].iloc[-1], week["A"].iloc[-1])
        self.assertAlmostEqual(wk["volume"]["A"].iloc[-1], p["volume"].loc[week.index, "A"].sum())
        self.assertEqual(comp.iloc[-1], int(end.weekday() == 4))
        self.assertTrue((comp.iloc[:-1] == 1).all())

    def test_month_incomplete_until_month_over(self):
        p = wide(n=60)
        end = p["close"].index[-1]
        _, comp_now = resample.resample_panels(p, "M", today=end)
        month_end = end + pd.offsets.MonthEnd(0)
        _, comp_later = resample.resample_panels(p, "M", today=month_end + pd.Timedelta(days=1))
        self.assertEqual(comp_later.iloc[-1], 1)
        if end < month_end - pd.Timedelta(days=3):
            self.assertEqual(comp_now.iloc[-1], 0)


class EndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert run_nightly.main([]) == 0
        cls.db = sqlite3.connect(os.environ["DB_PATH"])

    def q(self, sql, *a):
        return self.db.execute(sql, a).fetchall()

    def test_retention_and_universe(self):
        n_days = self.q("select count(distinct date) from daily")[0][0]
        self.assertEqual(n_days, config.KEEP_DAILY)
        syms = {r[0] for r in self.q("select distinct symbol from daily")}
        self.assertNotIn("NIFTYBEES", syms)     # ETF regex
        self.assertNotIn("DEADCO", syms)        # stopped trading
        self.assertFalse(any(s in syms for s in ("SYN005", "SYN042")))  # BE series

    def test_no_nan_leakage_and_types(self):
        self.assertEqual(self.q("select count(*) from daily where close is null")[0][0], 0)
        self.assertEqual(self.q("select typeof(tt_pass), typeof(rs_rating) from daily "
                                "where rs_rating is not null limit 1")[0], ("integer", "real"))
        self.assertGreater(self.q("select count(*) from daily where rs_line is not null")[0][0], 0)

    def test_weekly_monthly_present(self):
        self.assertLessEqual(self.q("select count(distinct date) from weekly")[0][0], config.KEEP_WEEKLY)
        self.assertLessEqual(self.q("select count(distinct date) from monthly")[0][0], config.KEEP_MONTHLY)
        self.assertEqual(self.q("select count(*) from weekly where is_complete is null")[0][0], 0)

    def test_idempotent_and_preserves_user_data(self):
        self.db.execute("UPDATE symbols SET industry='TEST' WHERE symbol='SYN001'")
        self.db.execute("INSERT INTO saved_scans(name, definition_json) VALUES('s','{}')")
        self.db.commit()
        before = self.q("select count(*) from daily")
        self.assertEqual(run_nightly.main([]), 0)                  # skipped: same date
        self.assertEqual(run_nightly.main(["--force"]), 0)         # full rebuild
        self.assertEqual(self.q("select count(*) from daily"), before)
        self.assertEqual(self.q("select industry from symbols where symbol='SYN001'")[0][0], "TEST")
        self.assertEqual(self.q("select count(*) from saved_scans")[0][0], 1)

    def test_trend_template_flag_is_consistent(self):
        rows = self.q("select close, sma_50, sma_150, sma_200, rs_rating, pct_from_low_52w, "
                      "pct_from_high_52w from daily where tt_pass=1")
        for c, s50, s150, s200, rsr, lo, hi in rows:
            self.assertTrue(c > s50 > s150 > s200 and rsr >= config.TT_MIN_RS and lo >= 30 and hi >= -25)


if __name__ == "__main__":
    unittest.main(verbosity=2)
