"""All tunables in one place. Override any of them with environment variables."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


DOTENV_PATH = ROOT / ".env"


def load_dotenv(path):
    """Read KEY=VALUE lines from `path` into os.environ. The LAST occurrence of a key in the file wins
    (standard dotenv); variables already set in the real environment are never overridden.
    Skipped when NSE_NO_DOTENV=1 (tests). Returns the number of variables it set."""
    if os.environ.get("NSE_NO_DOTENV") or not path.is_file():
        return 0
    found = {}
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if line.startswith("export "):
            line = line[7:].strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = (x.strip() for x in line.split("=", 1))
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:                      # trailing comment on an unquoted value
            value = value.split(" #", 1)[0].strip()
        if key:
            found[key] = value
    n = 0
    for key, value in found.items():
        if key not in os.environ:
            os.environ[key] = value
            n += 1
    return n


def env_report():
    """Plain-language lines explaining where settings come from (used in error messages)."""
    lines = [f".env file: {DOTENV_PATH} - " + ("found" if DOTENV_PATH.is_file() else "NOT FOUND")]
    if not DOTENV_PATH.is_file():
        for odd in (".env.txt", "env", ".env.example.txt"):
            if (ROOT / odd).is_file():
                lines.append(f"found '{odd}' - rename it to exactly '.env' (Windows Notepad often adds .txt)")
        lines.append("the file must sit in the project folder, next to README.md")
    elif os.environ.get("NSE_NO_DOTENV"):
        lines.append("NSE_NO_DOTENV is set, so .env is being ignored")
    return lines


DOTENV_LOADED = load_dotenv(DOTENV_PATH)


def _f(name, default):
    return type(default)(os.environ.get(name, default))


# --- locations -------------------------------------------------------------
NSE_REPO = Path(os.environ.get("NSE_REPO", ROOT.parent / "NSEDATA4ME"))
NSE_PYTHON = os.environ.get("NSE_PYTHON", sys.executable)
DB_PATH = Path(os.environ.get("DB_PATH", ROOT / "data" / "screener.db"))
SOURCE = os.environ.get("NSE_SOURCE", "nsedata4me")  # or "synthetic" (testing)
INDEX_NAME = os.environ.get("INDEX_NAME", "Nifty 500")  # benchmark for RS line

# --- history ---------------------------------------------------------------
# Calendar days read from Parquet every night. Must exceed the retained window
# plus indicator warm-up (SMA200 / 12m returns / monthly SMAs).
LOOKBACK_DAYS = _f("LOOKBACK_DAYS", 2500)
KEEP_DAILY = _f("KEEP_DAILY", 500)     # trading days
KEEP_WEEKLY = _f("KEEP_WEEKLY", 260)   # weeks (~5y)
KEEP_MONTHLY = _f("KEEP_MONTHLY", 60)  # months (~5y)

# --- universe (tradability) -----------------------------------------------
MIN_PRICE = _f("MIN_PRICE", 20.0)
MIN_TURNOVER = _f("MIN_TURNOVER", 2e7)       # 20-day avg traded value, rupees
MIN_BARS = _f("MIN_BARS", 60)                # allow recent IPOs
MIN_ACTIVE_DAYS_20 = _f("MIN_ACTIVE_DAYS_20", 15)  # traded on >=15 of last 20 days
EXCLUDE_REGEX = os.environ.get("EXCLUDE_REGEX", "BEES|ETF")
MAX_GAP_FFILL = _f("MAX_GAP_FFILL", 5)       # bridge short trading halts

# --- Minervini trend-template flag (tt_pass) --------------------------------
TT_MIN_RS = _f("TT_MIN_RS", 70)
TT_SMA200_UP_DAYS = _f("TT_SMA200_UP_DAYS", 22)   # ~1 month rising
TT_MIN_ABOVE_LOW = _f("TT_MIN_ABOVE_LOW", 30.0)   # % above 52w low
TT_MAX_BELOW_HIGH = _f("TT_MAX_BELOW_HIGH", 25.0) # % below 52w high

# --- sync / health ---------------------------------------------------------
HEALTHCHECK_STRICT = bool(int(os.environ.get("HEALTHCHECK_STRICT", "0")))
SYNC_TIMEOUT_SEC = _f("SYNC_TIMEOUT_SEC", 6 * 3600)  # first run downloads ~430 MB

# --- notifications (failures only, for now) --------------------------------
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# --- alerts -----------------------------------------------------------------
ALERT_CHANNELS = [c.strip() for c in os.environ.get("ALERT_CHANNELS", "telegram").split(",") if c.strip()]
NTFY_URL = os.environ.get("NTFY_URL", "")            # e.g. https://ntfy.sh/my-private-topic
NTFY_TOKEN = os.environ.get("NTFY_TOKEN", "")
ALERT_MAX_SYMBOLS = _f("ALERT_MAX_SYMBOLS", 40)      # symbols listed per message
ALERT_SEND_EMPTY = bool(int(os.environ.get("ALERT_SEND_EMPTY", "0")))

# --- api --------------------------------------------------------------------
API_TOKEN = os.environ.get("API_TOKEN", "")          # empty = no auth (VPN-only setups)
