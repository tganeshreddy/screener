"""One command that tests every module on synthetic data and says which one broke.

    python -m ops.selfcheck

Uses a throw-away database; never touches your real data or sends real alerts.
Modules that depend on a failed one are reported as SKIPPED, not as failures.
"""
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sh(args, env=None):
    env = {**(env or os.environ), "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    res = subprocess.run([sys.executable, *args], capture_output=True, text=True, encoding="utf-8",
                         errors="replace", cwd=ROOT, env=env)
    return res.returncode, (res.stdout + res.stderr)


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="nse-selfcheck-")
    os.environ.update(NSE_NO_DOTENV="1", NSE_SOURCE="synthetic", DB_PATH=os.path.join(tmp, "check.db"),
                      ALERT_CHANNELS="console", TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID="", API_TOKEN="")
    sys.path.insert(0, ROOT)
    results, failed = [], set()

    def check(name, fn, needs=()):
        if any(n in failed for n in needs):
            results.append((name, "SKIPPED", f"depends on failed: {', '.join(n for n in needs if n in failed)}"))
            failed.add(name)
            return
        try:
            detail = fn() or ""
            results.append((name, "PASS", detail))
        except Exception as exc:
            failed.add(name)
            tb = traceback.format_exc().strip().splitlines()[-1]
            results.append((name, "FAIL", f"{exc or tb}"[:400]))

    db_path = os.environ["DB_PATH"]

    def q(sql, *a):
        c = sqlite3.connect(db_path)
        try:
            return c.execute(sql, a).fetchall()
        finally:
            c.close()

    # ---- core
    def core():
        from core import db
        old = os.path.join(tmp, "old.db")
        c = sqlite3.connect(old)
        c.executescript("CREATE TABLE saved_scans(id INTEGER PRIMARY KEY, name TEXT, timeframe TEXT, "
                        "definition_json TEXT, alert_enabled INTEGER, created_at TEXT, updated_at TEXT);"
                        "CREATE TABLE scan_runs(id INTEGER PRIMARY KEY, scan_id INTEGER, run_date TEXT, hit_count INTEGER);")
        c.close()
        from pathlib import Path
        conn = db.connect(Path(old))
        assert "alert_mode" in db.columns(conn, "saved_scans"), "migration did not add alert_mode"
        assert "alerted_at" in db.columns(conn, "scan_runs"), "migration did not add alerted_at"
        return "schema + migration ok"
    check("core", core)

    # ---- worker
    def worker():
        rc, out = sh(["-m", "worker.run_nightly"])
        assert rc == 0, out[-600:]
        n = {t: q(f"SELECT COUNT(*) FROM {t}")[0][0] for t in ("daily", "weekly", "monthly")}
        assert all(n.values()), n
        return f"daily={n['daily']:,} weekly={n['weekly']:,} monthly={n['monthly']:,}"
    check("worker", worker, ("core",))

    # ---- detectors
    def detectors():
        rc, out = sh(["-m", "detectors.run"])
        assert rc == 0, out[-600:]
        n = q("SELECT COUNT(*) FROM signals")[0][0]
        assert n > 0, "signals empty"
        return f"signals={n:,}"
    check("detectors", detectors, ("worker",))

    def doctor():
        rc, out = sh(["-m", "ops.doctor"])
        assert rc == 0, out[-600:]
        return "no data-quality problems"
    check("ops.doctor", doctor, ("detectors",))

    # ---- scans
    def scans():
        rc, out = sh(["-m", "scans.cli", "presets", "install"])
        assert rc == 0, out[-400:]
        rc, out = sh(["-m", "scans.run"])
        assert rc == 0, out[-800:]
        runs = q("SELECT COUNT(*) FROM scan_runs")[0][0]
        hits = q("SELECT COUNT(*) FROM scan_results")[0][0]
        assert runs > 0 and hits > 0, (runs, hits)
        rc, out = sh(["-m", "scans.run"])                  # idempotent
        assert rc == 0 and q("SELECT COUNT(*) FROM scan_runs")[0][0] == runs, "second run changed history"
        return f"{q('SELECT COUNT(*) FROM saved_scans')[0][0]} scans, {runs:,} runs, {hits:,} stored hits"
    check("scans", scans, ("detectors",))

    # ---- alerts (fake HTTP transport; nothing leaves the machine)
    def alerts():
        from alerts import channels, send
        from core import config, db
        from scans import runner
        conn = db.connect()
        runner.update_scan(conn, "Minervini · Trend Template", alert_enabled=True, alert_mode="all")
        sent = []
        channels._post = lambda url, data, headers=None, timeout=20: sent.append((url, data))
        config.ALERT_CHANNELS, config.TELEGRAM_BOT_TOKEN, config.TELEGRAM_CHAT_ID = ["telegram"], "T", "C"
        assert send.main([]) == 0
        assert sent and "api.telegram.org" in sent[0][0], "nothing sent"
        n_first = len(sent)
        assert send.main([]) == 0 and len(sent) == n_first, "alert repeated"
        channels._post = lambda *a, **k: (_ for _ in ()).throw(OSError("network down"))
        conn.execute("UPDATE scan_runs SET alerted_at=NULL")
        assert send.main([]) == 1, "failure not reported"
        assert conn.execute("SELECT COUNT(*) FROM scan_runs WHERE alerted_at IS NOT NULL").fetchone()[0] == 0, \
            "marked alerted despite delivery failure"
        return f"sent {n_first} message(s); no duplicates; retry-on-failure ok"
    check("alerts", alerts, ("scans",))

    # ---- api service layer
    def api_service():
        from api import service as S
        from core import db
        ro = db.connect_ro()
        assert S.health(ro)["last_date"]
        r = S.preview(ro, {"all": [{"left": "rs_rating", "op": ">=", "right": 80}]})
        assert r["count"] > 0
        assert S.ohlc(ro, r["rows"][0]["symbol"], "monthly")["candles"]
        return f"preview returned {r['count']} rows"
    check("api.service", api_service, ("scans",))

    def api_http():
        from tests import api_wiring
        mode, bad = api_wiring.run()
        assert not bad, f"[{mode}] " + " | ".join(bad[:4])
        return f"all routes ok via {mode}"
    check("api.routes", api_http, ("api.service",))

    # ---- pipeline orchestration
    def pipeline():
        rc, out = sh(["-m", "ops.pipeline", "--only", "detectors,scans,alerts"])
        assert rc == 0, out[-800:]
        return "stages isolated and ordered"
    check("ops.pipeline", pipeline, ("scans",))

    # ---- web UI
    def web():
        node = shutil.which("node")
        if not node:
            return "node not installed - UI smoke test skipped"
        fx = os.path.join(tmp, "fx.json")
        env = dict(os.environ, PYTHONPATH=ROOT)
        rc, out = sh(["tests/make_fixtures.py", fx], env)
        assert rc == 0, out[-500:]
        res = subprocess.run([node, "tests/web_test.js", fx], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", cwd=ROOT)
        assert res.returncode == 0, (res.stdout + res.stderr)[-600:]
        return res.stdout.strip()
    check("web.ui", web, ("scans",))

    width = max(len(r[0]) for r in results)
    print()
    for name, status, detail in results:
        mark = {"PASS": "✅", "FAIL": "❌", "SKIPPED": "⏭ "}[status]
        print(f"{mark} {name:<{width}}  {status:<7} {detail}")
    bad = [r for r in results if r[1] == "FAIL"]
    print(f"\n{len(results) - len(bad)}/{len(results)} modules ok" + (f" - fix first: {bad[0][0]}" if bad else ""))
    shutil.rmtree(tmp, ignore_errors=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
