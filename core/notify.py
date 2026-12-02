"""Minimal Telegram sender (stdlib only). Used for failure alerts in phase 1-2."""
import logging
import urllib.parse
import urllib.request

from . import config

log = logging.getLogger(__name__)


def send(text: str) -> bool:
    if not (config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID):
        log.info("Telegram not configured; message not sent: %s", text)
        return False
    url = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage"
    data = urllib.parse.urlencode(
        {"chat_id": config.TELEGRAM_CHAT_ID, "text": text[:4000]}
    ).encode()
    try:
        urllib.request.urlopen(url, data=data, timeout=20).read()
        return True
    except Exception as exc:  # never let alerting crash the pipeline
        log.warning("Telegram send failed: %s", exc)
        return False
