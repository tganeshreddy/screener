"""Phase 1: run NSEDATA4ME's sync.py + healthcheck.py and report what it produced."""
import json
import logging
import os
import subprocess

from core import config

log = logging.getLogger(__name__)


class SyncError(RuntimeError):
    pass


def _run(script: str, extra=()):
    cmd = [config.NSE_PYTHON, script, *extra]
    log.info("running %s (cwd=%s)", " ".join(cmd), config.NSE_REPO)
    return subprocess.run(
        cmd,
        cwd=config.NSE_REPO,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        timeout=config.SYNC_TIMEOUT_SEC,
        env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
    )


def run_sync() -> None:
    """Update the Parquet store. Raises SyncError if sync.py fails."""
    if not (config.NSE_REPO / "sync.py").exists():
        raise SyncError(f"sync.py not found in NSE_REPO={config.NSE_REPO}")

    res = _run("sync.py")
    tail = (res.stdout or "")[-1500:]
    if res.returncode != 0:
        raise SyncError(f"sync.py exited {res.returncode}\n{tail}\n{(res.stderr or '')[-1500:]}")
    log.info("sync.py ok\n%s", tail)

    hc = _run("healthcheck.py")
    if hc.returncode != 0:
        msg = f"healthcheck.py exited {hc.returncode}\n{(hc.stdout or '')[-1500:]}"
        if config.HEALTHCHECK_STRICT:
            raise SyncError(msg)
        log.warning(msg)
    else:
        log.info("healthcheck ok")


def last_synced_date():
    """Cheap pre-check: read `last_synced` from NSEDATA4ME's data/meta.json.

    Returns 'YYYY-MM-DD' or None if the file/key is missing (caller then just
    loads the data and uses the real max date).
    """
    meta = config.NSE_REPO / "data" / "meta.json"
    try:
        value = json.loads(meta.read_text(encoding="utf-8")).get("last_synced")
        return str(value)[:10] if value else None
    except Exception as exc:
        log.debug("could not read %s: %s", meta, exc)
        return None
