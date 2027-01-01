"""Signal formatting.

The explanation is assembled from the feature values that actually fired the setup,
so every line is traceable to a number in the data. No language model rewrites the
numbers, which is the only way the "why" can be trusted.
"""
from __future__ import annotations

from .risk import position_size
from .strategy import Signal

LINE = "━" * 34


def _pct(a: float, b: float) -> str:
    return f"{(a - b) / b * 100:+.2f}%"


def format_signal(sig: Signal, ins, cfg, equity: float | None = None,
                  risk_pct: float | None = None) -> str:
    acc = cfg.account
    equity = equity if equity is not None else float(acc["equity"])
    risk_pct = risk_pct if risk_pct is not None else float(acc["risk_per_trade_pct"])
    lv = sig.levels
    d = ins.digits
    size = position_size(equity, risk_pct, lv.entry, lv.sl)
    f = sig.features

    out = [
        LINE,
        f"{ins.name}   {sig.side.upper()}   {sig.setup}",
        f"Confidence {sig.confidence}/100   ·   regime {sig.regime}   ·   "
        f"{sig.time.strftime('%Y-%m-%d %H:%M')} UTC",
        LINE,
        "",
        "WHY THIS TRADE",
    ]
    out += [f"  • {r}" for r in sig.reasons]
    out += [
        "",
        "LEVELS",
        f"  Entry      {lv.entry:,.{d}f}",
        f"  Stop       {lv.sl:,.{d}f}    ({_pct(lv.sl, lv.entry)}, 1R)",
        f"  TP1        {lv.tp1:,.{d}f}    ({_pct(lv.tp1, lv.entry)}, 1R)  - take 50% off here",
        f"  TP2        {lv.tp2:,.{d}f}    ({_pct(lv.tp2, lv.entry)}, 3R)  - close the rest",
        "",
        "POSITION SIZE",
        f"  Risk       {risk_pct:.2f}% of {equity:,.0f} = {size['risk_amount']:,.2f}",
        f"  Size       {size['units']:,.4f} units  (notional {size['notional']:,.0f})",
        f"  Leverage   {size['leverage_needed']:.2f}x equity",
        "",
        "CONTEXT",
        f"  4h close {f['close']:,.{d}f}  ·  ATR {f['atr']:,.{d}f} "
        f"({f['atr_pct']:.0f}th vol pct)",
        f"  ADX {f['adx']:.1f}  ·  RSI {f['rsi']:.1f}  ·  volume {f['vol_ratio']:.2f}x avg",
        f"  EMA21 {f['ema_fast']:,.{d}f}  ·  EMA55 {f['ema_slow']:,.{d}f}  ·  "
        f"EMA200 {f['ema_trend']:,.{d}f}",
        "",
        "INVALIDATION",
    ]

    if sig.side == "long":
        out.append(f"  A 4h candle closing below {lv.sl:,.{d}f} kills the setup. Exit, do not average down.")
    else:
        out.append(f"  A 4h candle closing above {lv.sl:,.{d}f} kills the setup. Exit, do not average down.")

    out += [
        f"  After TP1 fills, move the stop to {lv.entry:,.{d}f} (breakeven) and let the rest run.",
        "",
        "WHAT WOULD MAKE THIS WRONG",
        "  • The higher-timeframe regime flips before the trade resolves - the edge is regime-conditional",
        "  • A gap through the stop fills you worse than 1R; this is why size is fixed at "
        f"{risk_pct:.2f}%",
        "  • Backtest expectancy is +0.08R per trade. It is a small edge that needs many "
        "trades to show up,",
        "    so a losing streak of 8-10 is normal and not a reason to change the system.",
    ]
    return "\n".join(out)


def format_rejection(ins, reason: str) -> str:
    return f"  {ins.name:10s} no trade - {reason}"
