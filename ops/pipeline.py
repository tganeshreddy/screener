"""Run the nightly stages, each in its own process so one failure cannot take down the rest.

    python -m ops.pipeline                       # worker -> detectors -> scans -> alerts
    python -m ops.pipeline --only scans,alerts   # re-run part of it
    python -m ops.pipeline --skip alerts

Stage rules
  worker     fails -> stop (downstream would work on stale data) + notify
  detectors  fails -> continue (only scans using pattern fields are affected)
  scans      fails -> continue (per-scan errors are stored on the scan, others still run)
  alerts     always attempted; sends only runs that were not alerted yet
"""
import argparse
import logging
import os
import subprocess
import sys
import time

from core import notify

log = logging.getLogger("pipeline")
UTF_ENV = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}

STAGES = [
    ("worker", ["-m", "worker.run_nightly"], True),      # (name, argv, fatal)
    ("detectors", ["-m", "detectors.run"], False),
    ("scans", ["-m", "scans.run"], False),
    ("alerts", ["-m", "alerts.send"], False),
]


def run_stage(name, argv, timeout=8 * 3600):
    t0 = time.time()
    try:
        res = subprocess.run([sys.executable, *argv], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=timeout, env={**os.environ, **UTF_ENV})
        out = ((res.stdout or "") + (res.stderr or "")).strip()
        return res.returncode, out, time.time() - t0
    except subprocess.TimeoutExpired:
        return 124, f"{name} timed out after {timeout}s", time.time() - t0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--skip", default="")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    only = {s for s in args.only.split(",") if s}
    skip = {s for s in args.skip.split(",") if s}

    summary, stopped = [], False
    for name, mod_argv, fatal in STAGES:
        if (only and name not in only) or name in skip:
            continue
        if stopped:
            summary.append((name, "SKIPPED", 0.0))
            continue
        rc, out, secs = run_stage(name, mod_argv)
        log.info("[%s] exit=%d (%.0fs)\n%s", name, rc, secs, "\n".join(out.splitlines()[-12:]))
        summary.append((name, "ok" if rc == 0 else f"FAILED({rc})", secs))
        if rc != 0 and fatal:
            stopped = True

    failed = [n for n, s, _ in summary if s.startswith("FAILED")]
    for n, s, secs in summary:
        log.info("%-10s %-10s %5.0fs", n, s, secs)
    if failed:
        notify.send("⚠️ nse-screener pipeline: " + ", ".join(f"{n}={s}" for n, s, _ in summary))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
