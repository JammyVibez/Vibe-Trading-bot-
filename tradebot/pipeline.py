"""Wires data -> indicators -> regime into the frames the strategy and backtester need."""
from __future__ import annotations

import pandas as pd

from . import indicators, regime
from .config import Config, Instrument
from .data import INTERVAL_MS, load_candles, resample


def _drop_forming(df: pd.DataFrame, interval: str, now: pd.Timestamp) -> pd.DataFrame:
    if df.empty:
        return df
    step = pd.Timedelta(milliseconds=INTERVAL_MS[interval])
    last = df.index[-1]
    if last.tz is None:
        last = last.tz_localize("UTC")
    return df.iloc[:-1] if last + step > now else df


def prepare(cfg: Config, ins: Instrument, days: int | None = None,
            refresh_hours: float = 1.0) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Fetch the finest of the two timeframes, then resample up.

    Fetching 1h unconditionally silently produced hourly bars for the 5m and 15m
    profiles - the sub-hourly bars were fabricated by upsampling. Always base the
    fetch on the finer of entry/trend so a scalp profile really trades scalp bars.
    """
    tf = cfg.timeframes
    days = days or tf.get("history_days", 730)
    p = cfg.strategy

    # Fetch 1h when the entry is 1h or slower: resampling up from 1h is exact, while
    # Yahoo's native 4h grid is aligned differently and carries fewer bars. When the
    # entry is sub-hourly there is no choice but to fetch it directly.
    base_tf = min([tf["entry"], tf["trend"], "1h"], key=lambda x: INTERVAL_MS[x])
    base = load_candles(ins, base_tf, days, refresh_hours=refresh_hours)
    entry_raw = base if base_tf == tf["entry"] else resample(base, tf["entry"])
    htf_raw = base if base_tf == tf["trend"] else resample(base, tf["trend"])

    # A bar that is still forming has a truncated range, so its ATR collapses and the
    # volatility percentile reads near zero for every instrument at once. Decide on
    # closed bars only, which is also what the backtester assumes.
    now = pd.Timestamp.now(tz="UTC")
    entry_raw = _drop_forming(entry_raw, tf["entry"], now)
    htf_raw = _drop_forming(htf_raw, tf["trend"], now)

    entry = indicators.enrich(entry_raw, p)
    htf = regime.classify(indicators.enrich(htf_raw, p), p)

    aligned = regime.align_to_entry(htf, entry.index, tf["trend"])
    entry = pd.concat([entry, aligned], axis=1)
    return entry, htf
