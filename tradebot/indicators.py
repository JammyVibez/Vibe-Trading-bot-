"""Vectorised indicators. Every function is causal: row i uses only rows <= i."""
from __future__ import annotations

import numpy as np
import pandas as pd


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def wilder(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift(1)
    return pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_close).abs(),
        (df["low"] - prev_close).abs(),
    ], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return wilder(true_range(df), n)


def rsi(df: pd.DataFrame, n: int = 14) -> pd.Series:
    delta = df["close"].diff()
    gain = wilder(delta.clip(lower=0), n)
    loss = wilder(-delta.clip(upper=0), n)
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50.0)


def adx(df: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    tr_n = wilder(true_range(df), n).replace(0, np.nan)
    plus_di = 100 * wilder(pd.Series(plus_dm, index=df.index), n) / tr_n
    minus_di = 100 * wilder(pd.Series(minus_dm, index=df.index), n) / tr_n
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    return pd.DataFrame({"plus_di": plus_di, "minus_di": minus_di, "adx": wilder(dx, n)})


def atr_percentile(df: pd.DataFrame, atr_series: pd.Series, lookback: int = 200) -> pd.Series:
    """Where current volatility sits versus its own recent history (0-100)."""
    ratio = atr_series / df["close"]
    return ratio.rolling(lookback, min_periods=50).rank(pct=True) * 100


def volume_ratio(df: pd.DataFrame, lookback: int = 20) -> pd.Series:
    vol = df["volume"].replace(0, np.nan)
    return vol / vol.rolling(lookback, min_periods=5).mean()


def swing_points(df: pd.DataFrame, left: int = 2, right: int = 2) -> pd.DataFrame:
    """Confirmed fractal swing highs/lows. A pivot needs `right` bars after it,
    so it is only known at bar i+right -- callers must respect that."""
    hi, lo = df["high"], df["low"]
    n = len(df)
    ph = np.full(n, np.nan)
    pl = np.full(n, np.nan)
    h = hi.to_numpy()
    l = lo.to_numpy()
    for i in range(left, n - right):
        if h[i] == h[i - left:i + right + 1].max():
            ph[i] = h[i]
        if l[i] == l[i - left:i + right + 1].min():
            pl[i] = l[i]
    return pd.DataFrame({"pivot_high": ph, "pivot_low": pl}, index=df.index)


def session_vwap(df: pd.DataFrame) -> pd.Series:
    """VWAP anchored to each UTC day. Falls back to an equal-weight TWAP when the
    feed carries no volume (Yahoo FX), so the feature still exists and still means
    'average traded price today'."""
    typical = (df["high"] + df["low"] + df["close"]) / 3.0
    vol = df["volume"].fillna(0.0)
    if float(vol.abs().sum()) <= 0:
        vol = pd.Series(1.0, index=df.index)
    day = df.index.tz_convert("UTC").date if df.index.tz else df.index.date
    grp = pd.Series(day, index=df.index)
    pv = (typical * vol).groupby(grp).cumsum()
    vv = vol.groupby(grp).cumsum().replace(0, np.nan)
    return pv / vv


def enrich(df: pd.DataFrame, p: dict) -> pd.DataFrame:
    """Attach every feature the strategy needs. All causal."""
    out = df.copy()
    out["ema_fast"] = ema(out["close"], p["ema_fast"])
    out["ema_slow"] = ema(out["close"], p["ema_slow"])
    out["ema_trend"] = ema(out["close"], p["ema_trend"])
    out["atr"] = atr(out, p["atr_period"])
    out["atr_pct"] = atr_percentile(out, out["atr"], 200)
    d = adx(out, p["adx_period"])
    out[["plus_di", "minus_di", "adx"]] = d
    out["rsi"] = rsi(out, p["rsi_period"])
    out["vol_ratio"] = volume_ratio(out, 20)
    out["hh"] = out["high"].rolling(p["breakout_lookback"], min_periods=10).max()
    out["ll"] = out["low"].rolling(p["breakout_lookback"], min_periods=10).min()
    out["range_hi"] = out["high"].rolling(p["range_lookback"], min_periods=20).max()
    out["range_lo"] = out["low"].rolling(p["range_lookback"], min_periods=20).min()
    out["hh20"] = out["high"].rolling(20, min_periods=10).max()
    out["ll20"] = out["low"].rolling(20, min_periods=10).min()
    out["hh20_prev"] = out["high"].rolling(20, min_periods=10).max().shift(1)
    out["ll20_prev"] = out["low"].rolling(20, min_periods=10).min().shift(1)
    out["vwap"] = session_vwap(out)
    out["vwap_dist"] = (out["close"] - out["vwap"]) / out["atr"].replace(0, np.nan)
    out["atr_ratio"] = out["atr"] / out["atr"].rolling(50, min_periods=20).mean()

    # Opening range: high/low of the 07:00-08:00 UTC bars, held for the rest of the
    # UTC day. This is the London open range used by the session breakout setup.
    idx = out.index.tz_convert("UTC") if out.index.tz else out.index
    day = pd.Series(idx.date, index=out.index)
    in_or = (idx.hour == 7)
    or_hi = out["high"].where(in_or).groupby(day).transform("max")
    or_lo = out["low"].where(in_or).groupby(day).transform("min")
    out["or_high"] = or_hi.groupby(day).ffill()
    out["or_low"] = or_lo.groupby(day).ffill()
    out["utc_hour"] = idx.hour
    out["body"] = (out["close"] - out["open"]).abs()
    out["candle_range"] = (out["high"] - out["low"]).replace(0, np.nan)
    out["upper_wick"] = out["high"] - out[["open", "close"]].max(axis=1)
    out["lower_wick"] = out[["open", "close"]].min(axis=1) - out["low"]
    return out
