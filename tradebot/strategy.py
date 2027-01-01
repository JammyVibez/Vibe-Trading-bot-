"""Setup detection.

Three setups, each only allowed to fire in the regime it belongs to:

  BREAKOUT_RETEST  volatility contraction followed by expansion through structure
  TREND_PULLBACK   deep pullback in an established trend, entered on a momentum reclaim
  RANGE_FADE       rejection at a range extreme, only when ADX confirms no trend

Every signal carries the exact feature values that fired it, so the written
explanation is always traceable to real numbers rather than a generated story.

Speed note: all features are pulled into numpy arrays once per instrument, then
detection is a cheap integer loop. A full 2-year hourly scan takes about a second.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from . import regime as rg
from .risk import Levels, build_levels

BREAKOUT_RETEST = "BREAKOUT_RETEST"
TREND_PULLBACK = "TREND_PULLBACK"
RANGE_FADE = "RANGE_FADE"

_COLS = ["open", "high", "low", "close", "ema_fast", "ema_slow", "ema_trend", "atr",
         "atr_pct", "adx", "plus_di", "minus_di", "rsi", "vol_ratio", "hh", "ll",
         "range_hi", "range_lo", "upper_wick", "lower_wick", "candle_range",
         "hh20", "ll20"]


@dataclass
class Signal:
    index: int
    time: pd.Timestamp
    symbol: str
    side: str
    setup: str
    entry_ref: float
    sl: float
    atr: float
    confidence: int
    regime: str
    reasons: list[str] = field(default_factory=list)
    features: dict[str, Any] = field(default_factory=dict)
    levels: Levels | None = None


class Detector:
    def __init__(self, df: pd.DataFrame, p: dict, symbol: str = ""):
        self.p = p
        self.symbol = symbol
        self.index = df.index
        self.n = len(df)
        for c in _COLS:
            setattr(self, c, df[c].to_numpy(dtype=float))
        self.regime = df["htf_regime"].astype(object).to_numpy()
        self.regime_age = df["htf_regime_age"].to_numpy(dtype=float)
        self.htf_adx = df["htf_adx"].to_numpy(dtype=float)
        self.htf_atr_pct = df["htf_atr_pct"].to_numpy(dtype=float)

    # ------------------------------------------------------------------ helpers
    def _at(self, i: int, name: str, default: float = 0.0) -> float:
        v = getattr(self, name)[i]
        return default if not np.isfinite(v) else float(v)

    def detect(self, i: int) -> Signal | None:
        """Evaluate bar i, which must be closed. Never reads i+1..n."""
        if i < 230 or i >= self.n:
            return None
        p = self.p
        atr = self.atr[i]
        if not np.isfinite(atr) or atr <= 0:
            return None
        pct = self._at(i, "atr_pct", 50.0)
        if pct > p["max_atr_percentile"] or pct < p["min_atr_percentile"]:
            return None

        c, o = self.close[i], self.open[i]
        reg = self.regime[i]
        if not isinstance(reg, str):
            return None

        sig = self._breakout(i, reg, c, o, atr)
        if sig is None:
            sig = self._pullback(i, reg, c, o, atr)
        if sig is None:
            sig = self._range_fade(i, reg, c, o, atr)
        if sig is None or sig.levels is None:
            return None
        if sig.levels.rr_tp2 < p["min_rr"]:
            return None

        sig.features = {
            "close": c, "atr": atr, "atr_pct": pct, "adx": self._at(i, "adx"),
            "rsi": self._at(i, "rsi"), "vol_ratio": self._at(i, "vol_ratio", 1.0),
            "ema_fast": self._at(i, "ema_fast"), "ema_slow": self._at(i, "ema_slow"),
            "ema_trend": self._at(i, "ema_trend"), "htf_regime": reg,
            "htf_adx": self._at(i, "htf_adx"), "htf_atr_pct": self._at(i, "htf_atr_pct"),
            "rr_tp2": sig.levels.rr_tp2, "regime_age": int(self._at(i, "regime_age")),
        }
        sig.confidence = self._score(sig, i)
        return sig if sig.confidence >= p["min_confidence"] else None

    # ------------------------------------------------------------------ setups
    def _breakout(self, i, reg, c, o, atr) -> Signal | None:
        p = self.p
        if reg not in (rg.COMPRESSION, rg.TREND_UP, rg.TREND_DOWN):
            return None
        # never take a breakout that fights the daily trend
        long_ok = reg in (rg.COMPRESSION, rg.TREND_UP)
        short_ok = reg in (rg.COMPRESSION, rg.TREND_DOWN)
        vr = self._at(i, "vol_ratio", 1.0)
        if vr < 1.2:
            return None
        atr_prev = self.atr[i - 3]
        if not np.isfinite(atr_prev) or atr <= atr_prev * 1.01:
            return None
        prev_hh, prev_ll = self.hh[i - 1], self.ll[i - 1]

        if long_ok and np.isfinite(prev_hh) and c > prev_hh and c > o and (c - prev_hh) / atr <= 1.0:
            sl = min(self.low[i], prev_hh) - p["stop_buffer_atr"] * atr
            lv = build_levels("long", c, sl, p)
            if lv is None:
                return None
            s = Signal(i, self.index[i], self.symbol, "long", BREAKOUT_RETEST, c, sl, atr,
                       0, reg, levels=lv)
            s.reasons += [
                f"higher timeframe regime is {reg}, so expansion has room to continue",
                f"price closed above the prior {p['breakout_lookback']}-bar high ({prev_hh:.6g}) "
                f"by {(c - prev_hh) / atr:.2f} ATR",
                f"volume {vr:.2f}x its 20-bar average and ATR expanding "
                f"({atr_prev / atr * 100:.0f}% -> 100%) - this is expansion, not a drift",
                f"stop sits {p['stop_buffer_atr']} ATR beyond the breakout level ({sl:.6g}), keeping risk tight "
                f"relative to the move being targeted",
            ]
            return s

        if short_ok and np.isfinite(prev_ll) and c < prev_ll and c < o and (prev_ll - c) / atr <= 1.0:
            sl = max(self.high[i], prev_ll) + p["stop_buffer_atr"] * atr
            lv = build_levels("short", c, sl, p)
            if lv is None:
                return None
            s = Signal(i, self.index[i], self.symbol, "short", BREAKOUT_RETEST, c, sl, atr,
                       0, reg, levels=lv)
            s.reasons += [
                f"higher timeframe regime is {reg}, so expansion has room to continue",
                f"price closed below the prior {p['breakout_lookback']}-bar low ({prev_ll:.6g}) "
                f"by {(prev_ll - c) / atr:.2f} ATR",
                f"volume {vr:.2f}x its 20-bar average and ATR expanding - this is expansion, not a drift",
                f"stop sits {p['stop_buffer_atr']} ATR beyond the breakout level ({sl:.6g}), keeping risk tight "
                f"relative to the move being targeted",
            ]
            return s
        return None

    def _pullback(self, i, reg, c, o, atr) -> Signal | None:
        p = self.p
        if reg not in rg.TREND_STATES:
            return None
        up = reg == rg.TREND_UP
        sign = 1 if up else -1
        ema_f = self._at(i, "ema_fast")
        ema_s = self._at(i, "ema_slow")
        rsi = self._at(i, "rsi", 50.0)

        # a real retrace, not noise: at least 1.2 ATR off the recent extreme
        extreme = self._at(i, "hh20") if up else self._at(i, "ll20")
        depth = (extreme - c) * sign / atr
        if depth < 1.2:
            return None
        # trend still intact: price holds the slower mean
        if (c < ema_s) if up else (c > ema_s):
            return None
        # the pullback actually tagged the fast mean within the last 5 bars
        recent = self.low[i - 5:i + 1] if up else self.high[i - 5:i + 1]
        tagged = recent.min() <= ema_f if up else recent.max() >= ema_f
        if not tagged:
            return None
        # momentum reclaim: close breaks the previous bar's extreme in trend direction
        reclaim = (c > self.high[i - 1]) if up else (c < self.low[i - 1])
        if not reclaim:
            return None
        rsi_ok = 35 <= rsi <= 62 if up else 38 <= rsi <= 65
        if not rsi_ok:
            return None

        swing = self.low[i - 5:i + 1].min() if up else self.high[i - 5:i + 1].max()
        sl = swing - p["stop_buffer_atr"] * atr if up else swing + p["stop_buffer_atr"] * atr
        lv = build_levels("long" if up else "short", c, sl, p)
        if lv is None:
            return None
        s = Signal(i, self.index[i], self.symbol, "long" if up else "short", TREND_PULLBACK,
                   c, sl, atr, 0, reg, levels=lv)
        stack = ("fast EMA above slow EMA above the 200-EMA" if up
                 else "fast EMA below slow EMA below the 200-EMA")
        band = "35-62" if up else "38-65"
        s.reasons += [
            f"higher timeframe regime is {reg}: {stack}",
            f"price retraced {depth:.2f} ATR from the recent {'high' if up else 'low'} - "
            f"a real pullback, not a shallow wiggle",
            f"pullback tagged the fast EMA and closed back through the prior bar's "
            f"{'high' if up else 'low'} - momentum has turned back with the trend",
            f"RSI {rsi:.1f} reset into the {band} band, leaving room in the trend direction",
            f"stop {p['stop_buffer_atr']} ATR beyond the pullback swing ({swing:.6g})",
        ]
        return s

    def _range_fade(self, i, reg, c, o, atr) -> Signal | None:
        p = self.p
        if reg != rg.RANGE:
            return None
        hi, lo = self.range_hi[i], self.range_lo[i]
        if not (np.isfinite(hi) and np.isfinite(lo)) or hi <= lo:
            return None
        width = hi - lo
        pos = (c - lo) / width
        cr = max(self._at(i, "candle_range", 1e-12), 1e-12)
        uw = self._at(i, "upper_wick") / cr
        lw = self._at(i, "lower_wick") / cr
        rsi = self._at(i, "rsi", 50.0)

        if pos >= 0.85 and uw >= 0.45 and c < o and rsi >= 65:
            sl = hi + p["stop_buffer_atr"] * atr
            lv = build_levels("short", c, sl, p)
            if lv is None:
                return None
            s = Signal(i, self.index[i], self.symbol, "short", RANGE_FADE, c, sl, atr, 0, reg,
                       levels=lv)
            s.reasons += [
                f"higher timeframe ADX is below 20, so there is no trend to fight",
                f"price is {pos * 100:.0f}% up a {p['range_lookback']}-bar range ({lo:.6g} - {hi:.6g})",
                f"upper wick is {uw * 100:.0f}% of the candle with RSI {rsi:.1f} - buyers rejected",
            ]
            return s
        if pos <= 0.15 and lw >= 0.45 and c > o and rsi <= 35:
            sl = lo - p["stop_buffer_atr"] * atr
            lv = build_levels("long", c, sl, p)
            if lv is None:
                return None
            s = Signal(i, self.index[i], self.symbol, "long", RANGE_FADE, c, sl, atr, 0, reg,
                       levels=lv)
            s.reasons += [
                "higher timeframe ADX is below 20, so there is no trend to fight",
                f"price is {pos * 100:.0f}% up a {p['range_lookback']}-bar range ({lo:.6g} - {hi:.6g})",
                f"lower wick is {lw * 100:.0f}% of the candle with RSI {rsi:.1f} - sellers rejected",
            ]
            return s
        return None

    # ------------------------------------------------------------------ scoring
    def _score(self, sig: Signal, i: int) -> int:
        p = self.p
        s, notes = 45, sig.reasons
        age = self._at(i, "regime_age")
        if age >= 8:
            s += 6
            notes.append(f"regime has held {int(age)} higher-timeframe bars, so it is persistent "
                         f"rather than a fresh flip")
        elif age >= 4:
            s += 3

        adx = self._at(i, "adx")
        if adx >= 32:
            s += 8
            notes.append(f"ADX {adx:.1f} - strong directional momentum")
        elif adx >= 25:
            s += 5
            notes.append(f"ADX {adx:.1f} - directional market confirmed")

        vr = self._at(i, "vol_ratio", 1.0)
        if vr >= 1.5:
            s += 6
            notes.append(f"volume {vr:.2f}x its 20-bar average confirms participation")
        elif vr >= 1.15:
            s += 3

        rr = sig.levels.rr_tp2 if sig.levels else 0
        if rr >= 2.5:
            s += 8
            notes.append(f"payoff {rr:.2f}R at TP2 clears the 2.5R bar")
        elif rr >= p["min_rr"]:
            s += 4

        pct = self._at(i, "atr_pct", 50.0)
        if 20 <= pct <= 80:
            s += 5
            notes.append(f"volatility sits in the tradeable middle band ({pct:.0f}th percentile)")
        elif pct < 20:
            notes.append(f"volatility compressed ({pct:.0f}th percentile) - move may be slow")
        else:
            s -= 5

        rsi = self._at(i, "rsi", 50.0)
        if sig.side == "long" and 45 <= rsi <= 65:
            s += 5
            notes.append(f"RSI {rsi:.1f} has room to run without being overbought")
        if sig.side == "short" and 35 <= rsi <= 55:
            s += 5
            notes.append(f"RSI {rsi:.1f} has room to fall without being oversold")

        if sig.setup == BREAKOUT_RETEST:
            s += 4
        return int(max(0, min(100, s)))


def scan(df: pd.DataFrame, p: dict, symbol: str = "", cooldown: int = 12) -> list[Signal]:
    """All signals in a frame, with a per-instrument cooldown between them."""
    det = Detector(df, p, symbol)
    out: list[Signal] = []
    last = -10**9
    for i in range(det.n):
        if i - last < cooldown:
            continue
        sig = det.detect(i)
        if sig is not None:
            out.append(sig)
            last = i
    return out


def latest(df: pd.DataFrame, p: dict, symbol: str = "", lookback: int = 3) -> Signal | None:
    """Most recent signal within the last `lookback` closed bars, for live scanning."""
    det = Detector(df, p, symbol)
    for i in range(det.n - 1, max(det.n - 1 - lookback, 0), -1):
        sig = det.detect(i)
        if sig is not None:
            return sig
    return None
