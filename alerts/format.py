"""Turn scan changes into compact chat messages (Telegram HTML)."""
from datetime import datetime
from html import escape
from urllib.parse import quote

LIMIT = 3500  # Telegram caps at 4096 chars; stay well below


def tv_link(symbol: str) -> str:
    sym = symbol.replace("&", "_").replace("-", "_")      # TradingView's NSE naming
    return f"https://www.tradingview.com/chart/?symbol={quote('NSE:' + sym)}"


def _fmt_date(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d").strftime("%d %b %Y")
    except (TypeError, ValueError):
        return str(s)


def _line(symbol, close, snap):
    parts = [f"{close:,.2f}" if isinstance(close, (int, float)) else "-"]
    for key, fmt in (("chg_1d", "{:+.1f}%"), ("ret_13w", "13w {:+.0f}%"), ("ret_3m", "3m {:+.0f}%"),
                     ("rs_rating", "RS {:.0f}"), ("vol_ratio_20", "vol {:.1f}x"),
                     ("vol_ratio_10", "vol {:.1f}x")):
        v = snap.get(key)
        if isinstance(v, (int, float)):
            parts.append(fmt.format(v))
    return f'<a href="{tv_link(symbol)}">{escape(symbol)}</a>  ' + " · ".join(parts)


def build_messages(scan_name, run_date, rows, new_symbols, dropped, total, mode, max_symbols=40):
    """rows: [{symbol, close, snapshot}] to list. Returns list[str] (1+ messages)."""
    new_set = set(new_symbols)
    head = (f"🔔 <b>{escape(scan_name)}</b>\n{_fmt_date(run_date)} · "
            + (f"{len(new_symbols)} new of {total}" if mode == "new" else f"{total} hits"))
    shown = rows[:max_symbols]
    lines = []
    for r in shown:
        mark = "🆕 " if mode == "all" and r["symbol"] in new_set else ""
        lines.append(mark + _line(r["symbol"], r.get("close"), r.get("snapshot", {})))
    if len(rows) > len(shown):
        lines.append(f"… and {len(rows) - len(shown)} more")
    if dropped and mode == "new":
        lines.append("↘ dropped: " + escape(", ".join(dropped[:10])) + ("…" if len(dropped) > 10 else ""))

    msgs, cur = [], head
    for ln in lines:
        if len(cur) + len(ln) + 1 > LIMIT:
            msgs.append(cur)
            cur = head + " (cont.)"
        cur += "\n" + ln
    msgs.append(cur)
    return msgs
