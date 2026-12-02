"""Tradability filter. Decides which symbols are stored and ranked."""
import re

import pandas as pd

from core import config


def eligible_symbols(panels: dict, meta: pd.DataFrame) -> pd.Index:
    close, vol, turn = panels["close"], panels["volume"], panels["turnover"]
    last_date = close.index.max()

    traded_today = close.loc[last_date].notna()
    is_eq = meta["series"].reindex(close.columns) == "EQ"
    price_ok = close.loc[last_date] >= config.MIN_PRICE
    bars = close.notna().sum()
    turnover_20 = turn.iloc[-20:].mean()
    active_20 = (vol.iloc[-20:] > 0).sum()

    mask = (traded_today & is_eq & price_ok
            & (bars >= config.MIN_BARS)
            & (turnover_20 >= config.MIN_TURNOVER)
            & (active_20 >= config.MIN_ACTIVE_DAYS_20))

    if config.EXCLUDE_REGEX:
        rx = re.compile(config.EXCLUDE_REGEX, re.I)
        mask &= ~pd.Series(close.columns.map(lambda s: bool(rx.search(s))),
                           index=close.columns)
    return close.columns[mask.fillna(False).to_numpy()]
