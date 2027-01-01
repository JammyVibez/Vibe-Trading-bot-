"""Risk: stop placement, R-multiple targets, position sizing.

The stop is placed on market structure (swing + ATR buffer), never on a round
percentage. Targets are R-multiples of that structural risk, so every signal has
a measurable, comparable payoff before it is ever sent.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict


@dataclass
class Levels:
    side: str
    entry: float
    sl: float
    tp1: float
    tp2: float
    tp3: float
    risk_per_unit: float
    rr_tp2: float

    def as_dict(self) -> dict:
        return asdict(self)


def build_levels(side: str, entry: float, sl: float, p: dict) -> Levels | None:
    risk = (entry - sl) if side == "long" else (sl - entry)
    if risk <= 0:
        return None
    sign = 1 if side == "long" else -1
    tp1 = entry + sign * risk * p["tp1_r"]
    tp2 = entry + sign * risk * p["tp2_r"]
    tp3 = entry + sign * risk * 3.0
    return Levels(side, entry, sl, tp1, tp2, tp3, risk, abs(tp2 - entry) / risk)


def position_size(equity: float, risk_pct: float, entry: float, sl: float) -> dict:
    risk_amount = equity * risk_pct / 100.0
    risk_per_unit = abs(entry - sl)
    if risk_per_unit <= 0:
        return {"units": 0.0, "notional": 0.0, "risk_amount": 0.0}
    units = risk_amount / risk_per_unit
    return {
        "units": units,
        "notional": units * entry,
        "risk_amount": risk_amount,
        "leverage_needed": (units * entry) / equity if equity else 0.0,
    }


def round_to_tick(value: float, tick: float, digits: int) -> float:
    if tick <= 0:
        return round(value, digits)
    return round(round(value / tick) * tick, digits)
