"""Wires data -> indicators -> regime into the frames the strategy and backtester need."""
from __future__ import annotations

import pandas as pd

from . import indicators, regime
from .config import Config, Instrument
from .data import load_candles, resample


def prepare(cfg: Config, ins: Instrument, days: int | None = None,
            refresh_hours: float = 1.0) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Always fetch 1h and resample up, so entry/trend timeframes are free to change."""
    tf = cfg.timeframes
    days = days or tf["history_days"]
    p = cfg.strategy

    base = load_candles(ins, "1h", days, refresh_hours=refresh_hours)
    entry_raw = resample(base, tf["entry"]) if tf["entry"] != "1h" else base
    htf_raw = resample(base, tf["trend"]) if tf["trend"] != "1h" else base

    entry = indicators.enrich(entry_raw, p)
    htf = regime.classify(indicators.enrich(htf_raw, p), p)

    aligned = regime.align_to_entry(htf, entry.index, tf["trend"])
    entry = pd.concat([entry, aligned], axis=1)
    return entry, htf
