"""Regime classifier. The single most important filter in the system: a setup that
works in a trend loses money in a range, so we refuse to fire one outside its regime.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

TREND_UP = "TREND_UP"
TREND_DOWN = "TREND_DOWN"
RANGE = "RANGE"
COMPRESSION = "COMPRESSION"
CHOP = "CHOP"

TREND_STATES = (TREND_UP, TREND_DOWN)


def classify(df: pd.DataFrame, p: dict) -> pd.DataFrame:
    """df must already be enriched on the trend timeframe."""
    out = df.copy()
    adx_min = 22.0
    up_stack = (out["ema_fast"] > out["ema_slow"]) & (out["ema_slow"] > out["ema_trend"])
    dn_stack = (out["ema_fast"] < out["ema_slow"]) & (out["ema_slow"] < out["ema_trend"])

    trend_up = (out["close"] > out["ema_trend"]) & up_stack & (out["adx"] >= adx_min) \
        & (out["plus_di"] > out["minus_di"])
    trend_dn = (out["close"] < out["ema_trend"]) & dn_stack & (out["adx"] >= adx_min) \
        & (out["minus_di"] > out["plus_di"])
    compression = (out["atr_pct"] <= 30) & (out["adx"] < 20)
    rng = (out["adx"] < 20) & ~compression
    chop = ~(trend_up | trend_dn | compression | rng)

    out["regime"] = np.select(
        [trend_up, trend_dn, compression, rng],
        [TREND_UP, TREND_DOWN, COMPRESSION, RANGE],
        default=CHOP,
    )
    # how long the current regime has held, in bars of the trend timeframe
    grp = (out["regime"] != out["regime"].shift()).cumsum()
    out["regime_age"] = out.groupby(grp).cumcount() + 1
    return out


def align_to_entry(regime: pd.DataFrame, entry_index: pd.DatetimeIndex,
                   trend_tf: str = "4h") -> pd.DataFrame:
    """Project trend-timeframe regime onto entry bars using only completed bars.

    A 4h candle labelled 00:00 is only usable once 04:00 arrives, so we shift the
    regime index forward by one trend bar before the as-of join.
    """
    from .data import tf_delta
    step = tf_delta(trend_tf)
    right = regime[["regime", "regime_age", "adx", "atr_pct", "close", "ema_trend"]].copy()
    right.index = right.index + step
    right = right.sort_index()
    right.columns = [f"htf_{c}" for c in right.columns]
    left = pd.DataFrame(index=entry_index)
    merged = pd.merge_asof(left, right, left_index=True, right_index=True,
                           direction="backward", allow_exact_matches=True)
    return merged
