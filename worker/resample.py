"""Daily panels -> weekly / monthly panels, labelled by the last *trading* day
in each period, plus an is_complete flag for the still-forming final bar."""
import pandas as pd

AGG = {"open": "first", "high": "max", "low": "min", "close": "last",
       "volume": "sum", "turnover": "sum"}


def resample_panels(p: dict, rule: str, today=None):
    """rule: 'W-FRI' or 'M'. Returns (panels, is_complete Series indexed by bar date)."""
    idx = p["close"].index
    key = idx.to_period(rule)
    out = {}
    for field, how in AGG.items():
        out[field] = getattr(p[field].groupby(key), how)()

    last_trading_day = pd.Series(idx, index=idx).groupby(key).max()
    bar_dates = pd.DatetimeIndex(last_trading_day.reindex(out["close"].index).values)
    period_end = out["close"].index.end_time.normalize()
    for field in out:
        out[field].index = bar_dates

    # every bar but the last is complete by definition; the last depends on the calendar
    today = pd.Timestamp(today or pd.Timestamp.now(tz="Asia/Kolkata").date()).normalize()
    last_weekday = pd.Timestamp(period_end[-1])
    while last_weekday.weekday() > 4:
        last_weekday -= pd.Timedelta(days=1)
    final_done = (bar_dates[-1] >= last_weekday) or (today > period_end[-1])
    complete = pd.Series(True, index=bar_dates)
    complete.iloc[-1] = final_done
    return out, complete.astype(int)
