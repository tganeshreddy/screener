"""Add a detector = write a module with NEEDS and compute(), then list it here."""
from . import streaks, tightness, vcp

DETECTORS = {"vcp": vcp, "tightness": tightness, "streaks": streaks}
