"""Tunable thresholds for the pattern detectors (edit and re-run `python -m detectors.run --force`)."""
import os


def _f(name, default):
    return type(default)(os.environ.get(name, default))


# --- VCP (volatility contraction), approximated with 3 consecutive 20-bar segments ending yesterday
SEG = _f("VCP_SEG", 20)                  # bars per segment (3 segments = base length)
MAX_LAST_DEPTH = _f("VCP_MAX_LAST_DEPTH", 12.0)   # % depth of the newest (tightest) segment
MAX_BASE_DEPTH = _f("VCP_MAX_BASE_DEPTH", 40.0)   # % depth of the whole base
MIN_CONTRACTIONS = _f("VCP_MIN_CONTRACTIONS", 2)
MAX_DRYUP = _f("VCP_MAX_DRYUP", 1.0)     # last-10-bar avg volume / 50-bar avg must be <= this
NEAR_PIVOT_PCT = _f("VCP_NEAR_PIVOT_PCT", 5.0)    # setup = close within this % below pivot
BREAKOUT_VOL = _f("VCP_BREAKOUT_VOL", 1.4)        # breakout volume vs prior-20-day average

# --- tightness
TIGHT_CLOSE_PCT = _f("TIGHT_CLOSE_PCT", 1.5)      # |close-to-close| <= this counts as a tight day
