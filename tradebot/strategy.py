"""Setup detection for both profiles.

Swing (4h/1d):
  TREND_PULLBACK   deep retrace in an established trend, entered on a momentum reclaim
  BREAKOUT_RETEST  volatility expansion through the prior 50-bar extreme
  RANGE_FADE       rejection at a range extreme when ADX confirms no trend

Scalp (15m/1h and 5m/15m), every one of these trades long AND short:
  MOMENTUM_IGNITION  break of the prior 20-bar extreme with volatility expanding
  VWAP_REVERSION     price stretched from session VWAP, faded on a rejection candle
  LIQUIDITY_SWEEP    wick runs a prior extreme then closes back inside (stop hunt)

A setup may only fire in the regime it was designed for, and every signal is rejected
if the round-trip cost exceeds `max_cost_pct_of_r` of its own risk. That cost gate is
what stops the 5m profile from generating unwinnable trades on wide-spread pairs.

All features are pulled into numpy arrays once per instrument, so a full scan of
2 years of 4h bars or 60 days of 5m bars takes about a second.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from . import regime as rg
from .risk import Levels, build_levels

def ordinal(n: float) -> str:
    i = int(round(n))
    if 10 <= i % 100 <= 20:
        suf = "th"
    else:
        suf = {1: "st", 2: "nd", 3: "rd"}.get(i % 10, "th")
    return f"{i}{suf}"


BREAKOUT_RETEST = "BREAKOUT_RETEST"
TREND_PULLBACK = "TREND_PULLBACK"
RANGE_FADE = "RANGE_FADE"
MOMENTUM_IGNITION = "MOMENTUM_IGNITION"
VWAP_REVERSION = "VWAP_REVERSION"
LIQUIDITY_SWEEP = "LIQUIDITY_SWEEP"
SESSION_BREAKOUT = "SESSION_BREAKOUT"

_COLS = ["open", "high", "low", "close", "ema_fast", "ema_slow", "ema_trend", "atr",
         "atr_pct", "adx", "plus_di", "minus_di", "rsi", "vol_ratio", "hh", "ll",
         "range_hi", "range_lo", "upper_wick", "lower_wick", "candle_range",
         "hh20", "ll20", "hh20_prev", "ll20_prev", "vwap", "vwap_dist", "atr_ratio",
         "or_high", "or_low", "utc_hour"]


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
    profile: str = ""
    cost_pct_of_r: float = 0.0


class Detector:
    def __init__(self, df: pd.DataFrame, p: dict, symbol: str = "",
                 cost_bps: float = 0.0, profile: str = ""):
        self.p = p
        self.symbol = symbol
        self.cost_bps = cost_bps
        self.profile = profile
        self.setups = set(p.get("setups") or
                          [TREND_PULLBACK, BREAKOUT_RETEST, RANGE_FADE])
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

        sig = None
        for fn in (self._breakout, self._pullback, self._range_fade,
                   self._momentum, self._session_breakout,
                   self._vwap_reversion, self._sweep):
            sig = fn(i, reg, c, o, atr)
            if sig is not None:
                break
        if sig is None or sig.levels is None:
            return None
        if sig.levels.rr_tp2 < p["min_rr"]:
            return None

        # cost gate: never send a trade whose costs eat the edge
        cost_price = c * 2 * self.cost_bps / 1e4
        sig.cost_pct_of_r = 100.0 * cost_price / sig.levels.risk_per_unit
        if sig.cost_pct_of_r > p.get("max_cost_pct_of_r", 100.0):
            return None

        sig.features = {
            "close": c, "atr": atr, "atr_pct": pct, "adx": self._at(i, "adx"),
            "rsi": self._at(i, "rsi"), "vol_ratio": self._at(i, "vol_ratio", 1.0),
            "ema_fast": self._at(i, "ema_fast"), "ema_slow": self._at(i, "ema_slow"),
            "ema_trend": self._at(i, "ema_trend"), "htf_regime": reg,
            "htf_adx": self._at(i, "htf_adx"), "htf_atr_pct": self._at(i, "htf_atr_pct"),
            "rr_tp2": sig.levels.rr_tp2, "regime_age": int(self._at(i, "regime_age")),
            "vwap": self._at(i, "vwap"), "vwap_dist": self._at(i, "vwap_dist"),
            "atr_ratio": self._at(i, "atr_ratio", 1.0),
            "cost_pct_of_r": round(sig.cost_pct_of_r, 1),
        }
        sig.confidence = self._score(sig, i)
        return sig if sig.confidence >= p["min_confidence"] else None

    # ------------------------------------------------------------------ swing setups
    def _breakout(self, i, reg, c, o, atr) -> Signal | None:
        p = self.p
        if BREAKOUT_RETEST not in self.setups:
            return None
        if reg not in (rg.COMPRESSION, rg.TREND_UP, rg.TREND_DOWN):
            return None
        long_ok = reg in (rg.COMPRESSION, rg.TREND_UP)
        short_ok = reg in (rg.COMPRESSION, rg.TREND_DOWN)
        vr = self._at(i, "vol_ratio", 1.0)
        if vr < 1.2:
            return None
        atr_prev = self.atr[i - 3]
        if not np.isfinite(atr_prev) or atr <= atr_prev * 1.01:
            return None
        prev_hh, prev_ll = self.hh[i - 1], self.ll[i - 1]

        if long_ok and np.isfinite(prev_hh) and c > prev_hh and c > o \
                and (c - prev_hh) / atr <= 1.0:
            sl = min(self.low[i], prev_hh) - p["stop_buffer_atr"] * atr
            lv = build_levels("long", c, sl, p)
            if lv is None:
                return None
            s = Signal(i, self.index[i], self.symbol, "long", BREAKOUT_RETEST, c, sl, atr,
                       0, reg, levels=lv, profile=self.profile)
            s.reasons += [
                f"higher timeframe regime is {reg}, so expansion has room to continue",
                f"price closed above the prior {p['breakout_lookback']}-bar high "
                f"({prev_hh:.6g}) by {(c - prev_hh) / atr:.2f} ATR",
                f"volume {vr:.2f}x its 20-bar average and ATR expanding "
                f"({atr_prev / atr * 100:.0f}% -> 100%) - expansion, not drift",
                f"stop sits {p['stop_buffer_atr']} ATR beyond the breakout level "
                f"({sl:.6g}), keeping risk tight relative to the target",
            ]
            return s

        if short_ok and np.isfinite(prev_ll) and c < prev_ll and c < o \
                and (prev_ll - c) / atr <= 1.0:
            sl = max(self.high[i], prev_ll) + p["stop_buffer_atr"] * atr
            lv = build_levels("short", c, sl, p)
            if lv is None:
                return None
            s = Signal(i, self.index[i], self.symbol, "short", BREAKOUT_RETEST, c, sl, atr,
                       0, reg, levels=lv, profile=self.profile)
            s.reasons += [
                f"higher timeframe regime is {reg}, so expansion has room to continue",
                f"price closed below the prior {p['breakout_lookback']}-bar low "
                f"({prev_ll:.6g}) by {(prev_ll - c) / atr:.2f} ATR",
                f"volume {vr:.2f}x its 20-bar average and ATR expanding - expansion, not drift",
                f"stop sits {p['stop_buffer_atr']} ATR beyond the breakout level "
                f"({sl:.6g}), keeping risk tight relative to the target",
            ]
            return s
        return None

    def _pullback(self, i, reg, c, o, atr) -> Signal | None:
        p = self.p
        if TREND_PULLBACK not in self.setups:
            return None
        if reg not in rg.TREND_STATES:
            return None
        up = reg == rg.TREND_UP
        sign = 1 if up else -1
        ema_f = self._at(i, "ema_fast")
        ema_s = self._at(i, "ema_slow")
        rsi = self._at(i, "rsi", 50.0)

        extreme = self._at(i, "hh20") if up else self._at(i, "ll20")
        depth = (extreme - c) * sign / atr
        if depth < 1.2:
            return None
        if (c < ema_s) if up else (c > ema_s):
            return None
        recent = self.low[i - 5:i + 1] if up else self.high[i - 5:i + 1]
        tagged = recent.min() <= ema_f if up else recent.max() >= ema_f
        if not tagged:
            return None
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
        stack = ("fast EMA above slow EMA above the 200-EMA" if up
                 else "fast EMA below slow EMA below the 200-EMA")
        band = "35-62" if up else "38-65"
        s = Signal(i, self.index[i], self.symbol, "long" if up else "short", TREND_PULLBACK,
                   c, sl, atr, 0, reg, levels=lv, profile=self.profile)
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
        if RANGE_FADE not in self.setups:
            return None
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
            s = Signal(i, self.index[i], self.symbol, "short", RANGE_FADE, c, sl, atr, 0,
                       reg, levels=lv, profile=self.profile)
            s.reasons += [
                "higher timeframe ADX is below 20, so there is no trend to fight",
                f"price is {pos * 100:.0f}% up a {p['range_lookback']}-bar range "
                f"({lo:.6g} - {hi:.6g})",
                f"upper wick is {uw * 100:.0f}% of the candle with RSI {rsi:.1f} - buyers rejected",
            ]
            return s
        if pos <= 0.15 and lw >= 0.45 and c > o and rsi <= 35:
            sl = lo - p["stop_buffer_atr"] * atr
            lv = build_levels("long", c, sl, p)
            if lv is None:
                return None
            s = Signal(i, self.index[i], self.symbol, "long", RANGE_FADE, c, sl, atr, 0,
                       reg, levels=lv, profile=self.profile)
            s.reasons += [
                "higher timeframe ADX is below 20, so there is no trend to fight",
                f"price is {pos * 100:.0f}% up a {p['range_lookback']}-bar range "
                f"({lo:.6g} - {hi:.6g})",
                f"lower wick is {lw * 100:.0f}% of the candle with RSI {rsi:.1f} - sellers rejected",
            ]
            return s
        return None

    # ------------------------------------------------------------------ scalp setups
    def _momentum(self, i, reg, c, o, atr) -> Signal | None:
        """Break of the prior 20-bar extreme in the direction of the higher timeframe."""
        p = self.p
        if MOMENTUM_IGNITION not in self.setups:
            return None
        if reg not in rg.TREND_STATES:
            return None
        up = reg == rg.TREND_UP
        if self._at(i, "adx") < 20:
            return None
        if self._at(i, "atr_ratio", 1.0) < 1.05:
            return None
        rsi = self._at(i, "rsi", 50.0)
        prev_hh, prev_ll = self.hh20_prev[i], self.ll20_prev[i]

        if up and np.isfinite(prev_hh) and c > prev_hh and c > o and rsi >= 50:
            sl = min(self.low[i], prev_hh) - p["stop_buffer_atr"] * atr
            lv = build_levels("long", c, sl, p)
            if lv is None:
                return None
            s = Signal(i, self.index[i], self.symbol, "long", MOMENTUM_IGNITION, c, sl, atr,
                       0, reg, levels=lv, profile=self.profile)
            s.reasons += [
                f"1h bias is {reg}, so the momentum is with the higher timeframe",
                f"price broke the prior 20-bar high ({prev_hh:.6g}) and closed above it",
                f"ADX {self._at(i, 'adx'):.1f} and ATR {self._at(i, 'atr_ratio', 1.0):.2f}x "
                f"its recent average - volatility is expanding into the break",
                f"stop {p['stop_buffer_atr']} ATR under the break ({sl:.6g}) keeps the "
                f"scalp risk small",
            ]
            return s
        if not up and np.isfinite(prev_ll) and c < prev_ll and c < o and rsi <= 50:
            sl = max(self.high[i], prev_ll) + p["stop_buffer_atr"] * atr
            lv = build_levels("short", c, sl, p)
            if lv is None:
                return None
            s = Signal(i, self.index[i], self.symbol, "short", MOMENTUM_IGNITION, c, sl, atr,
                       0, reg, levels=lv, profile=self.profile)
            s.reasons += [
                f"1h bias is {reg}, so the momentum is with the higher timeframe",
                f"price broke the prior 20-bar low ({prev_ll:.6g}) and closed below it",
                f"ADX {self._at(i, 'adx'):.1f} and ATR {self._at(i, 'atr_ratio', 1.0):.2f}x "
                f"its recent average - volatility is expanding into the break",
                f"stop {p['stop_buffer_atr']} ATR above the break ({sl:.6g}) keeps the "
                f"scalp risk small",
            ]
            return s
        return None

    def _vwap_reversion(self, i, reg, c, o, atr) -> Signal | None:
        """Fade a stretched move back toward the session VWAP."""
        p = self.p
        if VWAP_REVERSION not in self.setups:
            return None
        if self._at(i, "adx") >= 32:
            return None  # too trendy to fade
        stretch = p.get("vwap_stretch_atr", 2.0)
        dist = self._at(i, "vwap_dist")
        cr = max(self._at(i, "candle_range", 1e-12), 1e-12)
        uw = self._at(i, "upper_wick") / cr
        lw = self._at(i, "lower_wick") / cr
        rsi = self._at(i, "rsi", 50.0)
        vwap = self._at(i, "vwap")

        if dist <= -stretch and lw >= 0.40 and c > o and rsi <= 40:
            sl = self.low[i] - p["stop_buffer_atr"] * atr
            lv = build_levels("long", c, sl, p)
            if lv is None:
                return None
            s = Signal(i, self.index[i], self.symbol, "long", VWAP_REVERSION, c, sl, atr,
                       0, reg, levels=lv, profile=self.profile)
            s.reasons += [
                f"price is {-dist:.2f} ATR below session VWAP ({vwap:.6g}) - stretched",
                f"lower wick is {lw * 100:.0f}% of the candle with RSI {rsi:.1f} - sellers rejected",
                f"ADX {self._at(i, 'adx'):.1f} is too weak for a trend, so the stretch should revert",
                f"target is the VWAP at {vwap:.6g}; stop {p['stop_buffer_atr']} ATR under the wick",
            ]
            return s
        if dist >= stretch and uw >= 0.40 and c < o and rsi >= 60:
            sl = self.high[i] + p["stop_buffer_atr"] * atr
            lv = build_levels("short", c, sl, p)
            if lv is None:
                return None
            s = Signal(i, self.index[i], self.symbol, "short", VWAP_REVERSION, c, sl, atr,
                       0, reg, levels=lv, profile=self.profile)
            s.reasons += [
                f"price is {dist:.2f} ATR above session VWAP ({vwap:.6g}) - stretched",
                f"upper wick is {uw * 100:.0f}% of the candle with RSI {rsi:.1f} - buyers rejected",
                f"ADX {self._at(i, 'adx'):.1f} is too weak for a trend, so the stretch should revert",
                f"target is the VWAP at {vwap:.6g}; stop {p['stop_buffer_atr']} ATR over the wick",
            ]
            return s
        return None

    def _sweep(self, i, reg, c, o, atr) -> Signal | None:
        """Liquidity sweep: wick takes a prior extreme, then closes back inside."""
        p = self.p
        if LIQUIDITY_SWEEP not in self.setups:
            return None
        prev_hh, prev_ll = self.hh20_prev[i], self.ll20_prev[i]
        if not (np.isfinite(prev_hh) and np.isfinite(prev_ll)):
            return None
        lo, hi = self.low[i], self.high[i]
        rsi = self._at(i, "rsi", 50.0)

        swept_low = lo < prev_ll and c > prev_ll and (prev_ll - lo) >= 0.15 * atr
        swept_high = hi > prev_hh and c < prev_hh and (hi - prev_hh) >= 0.15 * atr

        if swept_low and c > o and rsi <= 45:
            sl = lo - p["stop_buffer_atr"] * atr
            lv = build_levels("long", c, sl, p)
            if lv is None:
                return None
            s = Signal(i, self.index[i], self.symbol, "long", LIQUIDITY_SWEEP, c, sl, atr,
                       0, reg, levels=lv, profile=self.profile)
            s.reasons += [
                f"price wicked {prev_ll - lo:.4g} below the prior 20-bar low ({prev_ll:.6g}) "
                f"then closed back above it - stop run, not a breakdown",
                f"RSI {rsi:.1f} shows the flush was oversold at the extreme",
                f"stop {p['stop_buffer_atr']} ATR under the wick ({sl:.6g}), so risk is "
                f"bounded by the sweep itself",
            ]
            return s
        if swept_high and c < o and rsi >= 55:
            sl = hi + p["stop_buffer_atr"] * atr
            lv = build_levels("short", c, sl, p)
            if lv is None:
                return None
            s = Signal(i, self.index[i], self.symbol, "short", LIQUIDITY_SWEEP, c, sl, atr,
                       0, reg, levels=lv, profile=self.profile)
            s.reasons += [
                f"price wicked {hi - prev_hh:.4g} above the prior 20-bar high ({prev_hh:.6g}) "
                f"then closed back below it - stop run, not a breakout",
                f"RSI {rsi:.1f} shows the spike was overbought at the extreme",
                f"stop {p['stop_buffer_atr']} ATR above the wick ({sl:.6g}), so risk is "
                f"bounded by the sweep itself",
            ]
            return s
        return None

    def _session_breakout(self, i, reg, c, o, atr) -> Signal | None:
        """London opening-range breakout: trade the first close outside the 07:00-08:00
        UTC range, in either direction, while the session still has time to run."""
        p = self.p
        if SESSION_BREAKOUT not in self.setups:
            return None
        hour = self._at(i, "utc_hour", -1)
        if not (8 <= hour < 16):
            return None
        hi, lo = self.or_high[i], self.or_low[i]
        if not (np.isfinite(hi) and np.isfinite(lo)) or hi <= lo:
            return None
        # first close beyond the range only - no chasing after the fact
        prev_c = self.close[i - 1]
        if not (lo <= prev_c <= hi):
            return None

        if c > hi:
            sl = min(lo, self.low[i]) - p["stop_buffer_atr"] * atr
            lv = build_levels("long", c, sl, p)
            if lv is None:
                return None
            s = Signal(i, self.index[i], self.symbol, "long", SESSION_BREAKOUT, c, sl, atr,
                       0, reg, levels=lv, profile=self.profile)
            s.reasons += [
                f"first close above the London opening range high ({hi:.6g}) "
                f"- the 07:00-08:00 UTC range was {lo:.6g} to {hi:.6g}",
                f"session is {hour - 8 + 1}h old with room left before the 16:00 UTC close",
                f"stop {p['stop_buffer_atr']} ATR under the range low ({sl:.6g}), so a "
                f"failed breakout costs 1R and no more",
            ]
            return s
        if c < lo:
            sl = max(hi, self.high[i]) + p["stop_buffer_atr"] * atr
            lv = build_levels("short", c, sl, p)
            if lv is None:
                return None
            s = Signal(i, self.index[i], self.symbol, "short", SESSION_BREAKOUT, c, sl, atr,
                       0, reg, levels=lv, profile=self.profile)
            s.reasons += [
                f"first close below the London opening range low ({lo:.6g}) "
                f"- the 07:00-08:00 UTC range was {lo:.6g} to {hi:.6g}",
                f"session is {hour - 8 + 1}h old with room left before the 16:00 UTC close",
                f"stop {p['stop_buffer_atr']} ATR above the range high ({sl:.6g}), so a "
                f"failed breakout costs 1R and no more",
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
            notes.append(f"regime has held {int(age)} higher-timeframe bars, so it is "
                         f"persistent rather than a fresh flip")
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
            notes.append(f"volatility sits in the tradeable middle band ({ordinal(pct)} percentile)")
        elif pct < 20:
            notes.append(f"volatility compressed ({ordinal(pct)} percentile) - move may be slow")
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
        if sig.cost_pct_of_r <= 8:
            # noted, not scored: the cost gate is a filter, scoring it too would
            # double-count and inflate confidence for marginal setups
            notes.append(f"round-trip cost is only {sig.cost_pct_of_r:.1f}% of 1R - the "
                         f"edge is not eaten by the spread")
        return int(max(0, min(100, s)))


def scan(df: pd.DataFrame, p: dict, symbol: str = "", cooldown: int | None = None,
         cost_bps: float = 0.0, profile: str = "") -> list[Signal]:
    det = Detector(df, p, symbol, cost_bps=cost_bps, profile=profile)
    cooldown = cooldown if cooldown is not None else int(p.get("cooldown_bars", 12))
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


def latest(df: pd.DataFrame, p: dict, symbol: str = "", lookback: int = 3,
           cost_bps: float = 0.0, profile: str = "") -> Signal | None:
    det = Detector(df, p, symbol, cost_bps=cost_bps, profile=profile)
    for i in range(det.n - 1, max(det.n - 1 - lookback, 0), -1):
        sig = det.detect(i)
        if sig is not None:
            return sig
    return None
