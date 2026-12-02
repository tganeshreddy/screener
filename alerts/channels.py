"""Delivery channels. Each has send(text) -> bool and never raises."""
import logging
import re
import urllib.error
import urllib.parse
import urllib.request

from core import config

log = logging.getLogger("alerts")


def _post(url, data: bytes, headers=None, timeout=20):
    """Single choke point for HTTP so tests can replace it."""
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST")
    return urllib.request.urlopen(req, timeout=timeout).read()


class Telegram:
    name = "telegram"

    def missing(self):
        return [k for k, v in (("TELEGRAM_BOT_TOKEN", config.TELEGRAM_BOT_TOKEN),
                               ("TELEGRAM_CHAT_ID", config.TELEGRAM_CHAT_ID)) if not v]

    def configured(self):
        return not self.missing()

    def send(self, text):
        try:
            body = urllib.parse.urlencode({
                "chat_id": config.TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML",
                "disable_web_page_preview": "true"}).encode()
            _post(f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage", body)
            return True
        except urllib.error.HTTPError as exc:       # Telegram explains itself in the response body
            try:
                detail = exc.read().decode("utf-8", "replace")[:200]
            except Exception:
                detail = ""
            hint = {401: "token is wrong or revoked", 400: "check TELEGRAM_CHAT_ID (and that the bot was started / added)",
                    403: "bot is blocked or not allowed to post in that chat (channels: make the bot an admin)",
                    404: "token is wrong"}.get(exc.code, "")
            log.warning("telegram failed: HTTP %s %s %s", exc.code, detail, f"-> {hint}" if hint else "")
            return False
        except Exception as exc:
            log.warning("telegram failed: %s", exc)
            return False


class Ntfy:
    name = "ntfy"

    def missing(self):
        return [] if config.NTFY_URL else ["NTFY_URL"]

    def configured(self):
        return not self.missing()

    def send(self, text):
        try:
            plain = re.sub(r"<a [^>]*>(.*?)</a>", r"\1", text)      # ntfy shows plain text
            plain = re.sub(r"</?b>", "", plain).replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
            headers = {"Title": "nse-screener", "Markdown": "no"}
            if config.NTFY_TOKEN:
                headers["Authorization"] = f"Bearer {config.NTFY_TOKEN}"
            _post(config.NTFY_URL, plain.encode(), headers)
            return True
        except Exception as exc:
            log.warning("ntfy failed: %s", exc)
            return False


class Console:
    name = "console"

    def missing(self):
        return []

    def configured(self):
        return True

    def send(self, text):
        try:
            print(text)
        except UnicodeEncodeError:       # exotic console: degrade instead of failing the alert
            print(text.encode("ascii", "replace").decode("ascii"))
        return True


REGISTRY = {"telegram": Telegram, "ntfy": Ntfy, "console": Console}


def active_channels():
    out = []
    for name in config.ALERT_CHANNELS:
        cls = REGISTRY.get(name)
        if cls is None:
            log.warning("unknown alert channel %r (ignored)", name)
            continue
        ch = cls()
        if ch.configured():
            out.append(ch)
        else:
            log.warning("channel %s is not configured - missing/empty: %s", name, ", ".join(ch.missing()))
    return out
