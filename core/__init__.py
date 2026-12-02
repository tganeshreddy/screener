"""Shared config / DB / helpers. Importing this package makes console output UTF-8 safe
(Windows consoles and pipes default to cp1252, which cannot print the emoji in alerts)."""
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:       # not a real text stream (e.g. captured by a test runner)
        pass
