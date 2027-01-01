"""Chart rendering: the visual proof behind every signal.

Draws the candles the setup fired on, the exact entry/stop/target bands, the moving
averages and structure levels that produced the decision, and the indicator panels
that gated it. Bars are plotted by position, not by timestamp, so weekend and
session gaps in FX/metals data do not leave misleading holes in the chart.
"""
from __future__ import annotations

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.patches import Rectangle

from .strategy import Signal

BG = "#0e1117"
FG = "#d8dee9"
GRID = "#1e2430"
UP = "#26a69a"
DOWN = "#ef5350"
ENTRY_C = "#42a5f5"
SL_C = "#ef5350"
TP_C = "#26a69a"
EMA_FAST = "#f6c343"
EMA_SLOW = "#ab47bc"
EMA_TREND = "#78909c"


def _style(ax):
    ax.set_facecolor(BG)
    for spine in ax.spines.values():
        spine.set_color(GRID)
    ax.tick_params(colors=FG, labelsize=8)
    ax.grid(color=GRID, linewidth=0.6, alpha=0.7)
    ax.yaxis.label.set_color(FG)


def _candles(ax, df: pd.DataFrame) -> None:
    x = np.arange(len(df))
    o = df["open"].to_numpy()
    h = df["high"].to_numpy()
    l = df["low"].to_numpy()
    c = df["close"].to_numpy()
    up = c >= o
    ax.vlines(x[up], l[up], h[up], color=UP, linewidth=0.9, zorder=3)
    ax.vlines(x[~up], l[~up], h[~up], color=DOWN, linewidth=0.9, zorder=3)
    body_low = np.minimum(o, c)
    height = np.abs(c - o)
    height = np.where(height == 0, (h - l) * 0.02 + 1e-12, height)
    ax.bar(x[up], height[up], bottom=body_low[up], color=UP, width=0.72, zorder=3)
    ax.bar(x[~up], height[~up], bottom=body_low[~up], color=DOWN, width=0.72, zorder=3)


def _fmt(v: float, digits: int) -> str:
    return f"{v:,.{digits}f}"


def render(sig: Signal, df: pd.DataFrame, ins, out_path: Path,
           bars: int = 160, digits: int = 5) -> Path:
    i = sig.index
    lo_i = max(0, i - bars + 1)
    window = df.iloc[lo_i:i + 1].copy()
    x0 = len(window) - 1

    vol = window["volume"].fillna(0.0).to_numpy()
    has_volume = bool(np.nansum(np.abs(vol)) > 0)

    fig = plt.figure(figsize=(15, 11 if has_volume else 10), facecolor=BG)
    if has_volume:
        gs = fig.add_gridspec(4, 1, height_ratios=[3.4, 1.0, 1.0, 0.8], hspace=0.09)
    else:
        gs = fig.add_gridspec(3, 1, height_ratios=[3.6, 1.0, 1.0], hspace=0.09)
    ax = fig.add_subplot(gs[0])
    ax_rsi = fig.add_subplot(gs[1], sharex=ax)
    ax_adx = fig.add_subplot(gs[2], sharex=ax)
    ax_vol = fig.add_subplot(gs[3], sharex=ax) if has_volume else None
    for a in [a for a in (ax, ax_rsi, ax_adx, ax_vol) if a is not None]:
        _style(a)

    _candles(ax, window)
    x = np.arange(len(window))
    for col, color, label in (("ema_fast", EMA_FAST, "EMA 21"),
                              ("ema_slow", EMA_SLOW, "EMA 55"),
                              ("ema_trend", EMA_TREND, "EMA 200")):
        ax.plot(x, window[col].to_numpy(), color=color, linewidth=1.2, label=label, zorder=4)

    lv = sig.levels
    span = x0 + 6
    right = span
    # reward / risk zones
    ax.add_patch(Rectangle((x0, min(lv.entry, lv.tp2)), right - x0, abs(lv.tp2 - lv.entry),
                           color=TP_C, alpha=0.10, zorder=1))
    ax.add_patch(Rectangle((x0, min(lv.entry, lv.sl)), right - x0, abs(lv.sl - lv.entry),
                           color=SL_C, alpha=0.12, zorder=1))

    for value, color, label, style in (
        (lv.entry, ENTRY_C, f"ENTRY {_fmt(lv.entry, digits)}", "-"),
        (lv.sl, SL_C, f"SL {_fmt(lv.sl, digits)}", "-"),
        (lv.tp1, TP_C, f"TP1 {_fmt(lv.tp1, digits)} (1R)", "--"),
        (lv.tp2, TP_C, f"TP2 {_fmt(lv.tp2, digits)} (3R)", "-"),
    ):
        ax.plot([x0, right], [value, value], color=color, linewidth=1.6,
                linestyle=style, zorder=5)
        ax.text(right + 0.4, value, f" {label}", color=color, fontsize=9,
                va="center", fontweight="bold")

    ax.scatter([x0], [sig.entry_ref], marker="^" if sig.side == "long" else "v",
               s=170, color=ENTRY_C, edgecolor="white", linewidth=1.2, zorder=6)

    reg = window["htf_regime"].to_numpy()
    for k in range(1, len(reg)):
        if reg[k] != reg[k - 1]:
            ax.axvline(k, color=GRID, linewidth=1.0, linestyle=":", zorder=0)

    ax_rsi.plot(x, window["rsi"].to_numpy(), color="#ffb74d", linewidth=1.1)
    ax_rsi.axhline(70, color=DOWN, linewidth=0.8, linestyle="--")
    ax_rsi.axhline(30, color=UP, linewidth=0.8, linestyle="--")
    ax_rsi.axhline(50, color=GRID, linewidth=0.8)
    ax_rsi.fill_between(x, 30, 70, color=FG, alpha=0.04)
    ax_rsi.set_ylabel("RSI 14", color=FG, fontsize=9)
    ax_rsi.set_ylim(0, 100)

    ax_adx.plot(x, window["adx"].to_numpy(), color="#4dd0e1", linewidth=1.1, label="ADX")
    ax_adx.plot(x, window["plus_di"].to_numpy(), color=UP, linewidth=0.7, alpha=0.7, label="+DI")
    ax_adx.plot(x, window["minus_di"].to_numpy(), color=DOWN, linewidth=0.7, alpha=0.7, label="-DI")
    ax_adx.axhline(22, color="#f6c343", linewidth=0.8, linestyle="--")
    ax_adx.set_ylabel("ADX", color=FG, fontsize=9)
    ax_adx.legend(loc="upper left", fontsize=7, facecolor=BG, edgecolor=GRID, labelcolor=FG, ncol=3)

    if ax_vol is not None:
        colors = np.where(window["close"].to_numpy() >= window["open"].to_numpy(), UP, DOWN)
        ax_vol.bar(x, vol, color=colors, alpha=0.55, width=0.72)
        ax_vol.plot(x, window["volume"].rolling(20, min_periods=1).mean().to_numpy(),
                    color="#f6c343", linewidth=1.0)
        ax_vol.set_ylabel("Vol", color=FG, fontsize=9)
        bottom = ax_vol
    else:
        bottom = ax_adx

    ticks = np.linspace(0, x0, min(8, x0 + 1)).astype(int)
    bottom.set_xticks(ticks)
    bottom.set_xticklabels([window.index[t].strftime("%d %b\n%H:%M") for t in ticks], fontsize=8)
    for a in [a for a in (ax, ax_rsi, ax_adx, ax_vol) if a is not None and a is not bottom]:
        plt.setp(a.get_xticklabels(), visible=False)

    f = sig.features
    title = (f"{ins.name}  |  {sig.side.upper()}  |  {sig.setup}  |  "
             f"confidence {sig.confidence}/100")
    ax.set_title(title, color=FG, fontsize=14, fontweight="bold", loc="left", pad=30)
    sub = (f"{ins.provider.upper()} {df.index[i].strftime('%Y-%m-%d %H:%M')} UTC   "
           f"|  regime {sig.regime}  |  R:R at TP2 = 1:{lv.rr_tp2:.1f}  "
           f"|  R = {_fmt(lv.risk_per_unit, digits)}  |  ATR {_fmt(sig.atr, digits)}")
    ax.text(0, 1.028, sub, transform=ax.transAxes, color="#9aa5b1", fontsize=9)

    ax.legend(loc="upper left", fontsize=8, facecolor=BG, edgecolor=GRID,
              labelcolor=FG, framealpha=0.85)
    ax.set_xlim(-1, right + 12)
    prices = window[["low", "high"]].to_numpy().ravel().tolist() + [lv.sl, lv.tp2]
    pad = (max(prices) - min(prices)) * 0.05
    ax.set_ylim(min(prices) - pad, max(prices) + pad)
    ax.set_ylabel(f"{ins.name}", color=FG, fontsize=9)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=115, facecolor=BG, bbox_inches="tight")
    plt.close(fig)
    return out_path
