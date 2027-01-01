"""Backtester.

Deliberately pessimistic so the numbers mean something:
  * entry at the NEXT bar's open, never at the signal bar's close
  * if a bar touches both stop and target, the stop is assumed to hit first
  * fees + half-spread + slippage charged on both sides
  * one position per instrument, no pyramiding, no compounding of size

Two exit engines:
  fixed - bank half at TP1, remainder exits at a fixed R target
  trail - bank half at TP1, then trail the remainder on ATR so a trend can run
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .strategy import Signal


@dataclass
class Trade:
    symbol: str
    side: str
    setup: str
    regime: str
    entry_time: pd.Timestamp
    entry: float
    sl: float
    tp1: float
    tp2: float
    risk: float
    exit_time: pd.Timestamp | None = None
    exit_reason: str = ""
    r_multiple: float = 0.0
    bars_held: int = 0
    confidence: int = 0


def _stats(trades: list[Trade]) -> dict:
    if not trades:
        return {"trades": 0, "win_rate": 0.0, "expectancy_r": 0.0, "total_r": 0.0,
                "profit_factor": 0.0, "max_dd_r": 0.0, "sharpe_r": 0.0, "avg_bars": 0.0}
    r = np.array([t.r_multiple for t in trades])
    n = len(r)
    wins, losses = r[r > 0], r[r < 0]
    equity = np.cumsum(r)
    peak = np.maximum.accumulate(np.concatenate([[0.0], equity]))[1:]
    gross_win = float(wins.sum()) if len(wins) else 0.0
    gross_loss = float(-losses.sum()) if len(losses) else 0.0
    sd = r.std(ddof=1) if n > 1 else 0.0
    return {
        "trades": n,
        "win_rate": round(100 * len(wins) / n, 1),
        "expectancy_r": round(float(r.mean()), 3),
        "total_r": round(float(r.sum()), 2),
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else float("inf"),
        "max_dd_r": round(float((equity - peak).min()), 2),
        "sharpe_r": round(float(r.mean() / sd * np.sqrt(n)), 2) if sd > 0 else 0.0,
        "avg_bars": round(float(np.mean([t.bars_held for t in trades])), 1),
    }


@dataclass
class BacktestResult:
    trades: list[Trade] = field(default_factory=list)
    symbol: str = ""

    @property
    def r_series(self) -> np.ndarray:
        return np.array([t.r_multiple for t in self.trades])

    def stats(self) -> dict:
        return _stats(self.trades)

    def by(self, key: str) -> dict[str, dict]:
        groups: dict[str, list[Trade]] = {}
        for t in self.trades:
            groups.setdefault(str(getattr(t, key)), []).append(t)
        return {k: _stats(v) for k, v in sorted(groups.items())}

    def walk_forward(self, split: float = 0.7) -> dict:
        if not self.trades:
            return {}
        ts = sorted(t.entry_time for t in self.trades)
        cut = ts[min(int(len(ts) * split), len(ts) - 1)]
        return {
            "split_at": str(cut.date()),
            "in_sample": _stats([t for t in self.trades if t.entry_time < cut]),
            "out_of_sample": _stats([t for t in self.trades if t.entry_time >= cut]),
        }


def _simulate(df: pd.DataFrame, sig: Signal, p: dict, cost_bps: float) -> Trade | None:
    i = sig.index
    if i + 1 >= len(df):
        return None
    entry = float(df.iloc[i + 1]["open"])
    if entry <= 0:
        return None

    sign = 1 if sig.side == "long" else -1
    entry_fill = entry * (1 + sign * cost_bps / 1e4)
    risk = (entry_fill - sig.sl) * sign
    if risk <= 0 or sig.levels is None:
        return None
    if (sig.levels.tp2 - entry_fill) * sign / risk < p["min_rr"]:
        return None

    tp1 = entry_fill + sign * risk * p["tp1_r"]
    tp2 = entry_fill + sign * risk * p["tp2_r"]
    f1 = p["tp1_fraction"]
    trail_mult = p.get("trail_atr_mult", 2.0)
    mode = p.get("exit_mode", "trail")
    atr = sig.atr

    remaining, realised = 1.0, 0.0
    stop = sig.sl
    reason = "time_stop"
    best = entry_fill
    last_j = i + 1

    for j in range(i + 1, min(i + 1 + p["max_bars_in_trade"], len(df))):
        bar = df.iloc[j]
        last_j = j
        hi, lo = float(bar["high"]), float(bar["low"])
        best = max(best, hi) if sign > 0 else min(best, lo)

        if lo <= stop if sign > 0 else hi >= stop:
            exit_fill = stop * (1 - sign * cost_bps / 1e4)
            realised += remaining * (exit_fill - entry_fill) * sign / risk
            reason = "stop" if remaining >= 1.0 else "trail_or_be"
            remaining = 0.0
            break

        if remaining >= 1.0 and (hi >= tp1 if sign > 0 else lo <= tp1):
            exit_fill = tp1 * (1 - sign * cost_bps / 1e4)
            realised += f1 * (exit_fill - entry_fill) * sign / risk
            remaining -= f1
            if p.get("be_after_tp1", False):
                stop = entry_fill

        if mode == "fixed" and remaining < 1.0 and (hi >= tp2 if sign > 0 else lo <= tp2):
            exit_fill = tp2 * (1 - sign * cost_bps / 1e4)
            realised += remaining * (exit_fill - entry_fill) * sign / risk
            remaining = 0.0
            reason = "target"
            break

        if mode == "trail" and remaining < 1.0:
            trail = best - sign * trail_mult * atr
            stop = max(stop, trail) if sign > 0 else min(stop, trail)
            if lo <= stop if sign > 0 else hi >= stop:
                exit_fill = stop * (1 - sign * cost_bps / 1e4)
                realised += remaining * (exit_fill - entry_fill) * sign / risk
                reason = "trail_exit"
                remaining = 0.0
                break

    if remaining > 0:
        exit_fill = float(df.iloc[last_j]["close"]) * (1 - sign * cost_bps / 1e4)
        realised += remaining * (exit_fill - entry_fill) * sign / risk

    return Trade(
        symbol=sig.symbol, side=sig.side, setup=sig.setup, regime=sig.regime,
        entry_time=df.index[i + 1], entry=entry_fill, sl=sig.sl, tp1=tp1, tp2=tp2,
        risk=risk, exit_time=df.index[last_j], exit_reason=reason,
        r_multiple=realised, bars_held=last_j - i, confidence=sig.confidence,
    )


def run(df: pd.DataFrame, p: dict, cost_bps: float, symbol: str,
        cooldown: int | None = None, profile: str = "") -> BacktestResult:
    from .strategy import scan

    trades: list[Trade] = []
    busy_until = None
    for sig in scan(df, p, symbol, cooldown, cost_bps=cost_bps, profile=profile):
        if busy_until is not None and sig.time < busy_until:
            continue  # one position per instrument, no pyramiding
        tr = _simulate(df, sig, p, cost_bps)
        if tr is not None:
            trades.append(tr)
            busy_until = tr.exit_time
    return BacktestResult(trades, symbol)
