"""Run every test suite, each in its own process:  python -m tests.run_all"""
import subprocess
import sys

SUITES = [["-m", "unittest", "tests.test_pipeline"], ["-m", "unittest", "tests.test_modules"],
          ["-m", "ops.selfcheck"]]

if __name__ == "__main__":
    bad = 0
    for s in SUITES:
        print("\n=== python", " ".join(s))
        bad += subprocess.run([sys.executable, *s]).returncode != 0
    print("\nALL PASSED" if not bad else f"\n{bad} suite(s) FAILED")
    sys.exit(1 if bad else 0)
