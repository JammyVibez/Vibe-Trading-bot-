"""Cross-source price agreement.

One feed can be stale, mis-scaled or plainly wrong, and a single bad print is enough to
fire a setup that does not exist. Where more than one independent source covers an
instrument, this compares their latest close and reports the spread, so a disagreeing
feed is visible instead of silently trusted.
"""
from __future__ import annotations

import pandas as pd

from . import tv
from .config import Instrument
from .data import fetch_binance, fetch_bybit, fetch_mt5, fetch_yahoo

# Which sources can plausibly cover an instrument, by asset group.
CANDIDATES = {
    "crypto": ["binance", "bybit", "tradingview", "mt5"],
    "metals": ["yahoo", "tradingview", "mt5"],
    "fx_major": ["yahoo", "tradingview", "mt5"],
    "fx_cross": ["yahoo", "tradingview", "mt5"],
    "index": ["yahoo", "tradingview", "mt5"],
    "deriv_synthetic": ["deriv"],
}

# A feed disagreeing by more than this is not a rounding artefact.
DIVERGENCE_WARN_PCT = 0.5


def _last_close(df: pd.DataFrame | None) -> float | None:
    if df is None or df.empty:
        return None
    return float(df["close"].iloc[-1])


def _ohlcv_source(cfg, ins: Instrument, source: str, interval: str) -> pd.DataFrame:
    """Bars from a concrete provider, bypassing the instrument's configured one."""
    days = cfg.profile()["timeframes"].get("history_days", 30)
    if source == "binance":
        return fetch_binance(ins, interval, min(days, 30))
    if source == "bybit":
        return fetch_bybit(ins, interval, min(days, 30))
    if source == "mt5":
        return fetch_mt5(ins, interval, min(days, 30))
    if source == "yahoo":
        return fetch_yahoo(ins, interval, min(days, 60))
    raise ValueError(source)


def compare(cfg, ins: Instrument, interval: str) -> dict:
    """Latest close from every source that can serve this instrument."""
    results = []
    for source in CANDIDATES.get(ins.group, ["yahoo"]):
        entry = {"source": source}
        try:
            if source == "tradingview":
                q = tv.quote(ins.name)
                if q is None:
                    raise RuntimeError("no TradingView symbol mapped")
                entry["close"] = q["price"]
                entry["tv_symbol"] = q["tv_symbol"]
                entry["tv_rating"] = q["tv_rating"]
                entry["volatility_d"] = q["volatility_d"]
            else:
                entry["close"] = _last_close(_ohlcv_source(cfg, ins, source, interval))
                if entry["close"] is None:
                    raise RuntimeError("no bars returned")
            entry["ok"] = True
        except Exception as exc:
            entry["ok"] = False
            entry["error"] = str(exc)[:180]
        results.append(entry)

    prices = [r["close"] for r in results if r.get("ok") and r.get("close")]
    if prices:
        mid = float(pd.Series(prices).median())
        for r in results:
            if r.get("ok") and r.get("close"):
                r["diff_pct"] = round((r["close"] - mid) / mid * 100, 4)
        worst = max(abs(r.get("diff_pct") or 0) for r in results)
        agree = worst <= DIVERGENCE_WARN_PCT
    else:
        mid, worst, agree = None, None, False

    return {
        "symbol": ins.name,
        "group": ins.group,
        "interval": interval,
        "median_price": mid,
        "max_divergence_pct": round(worst, 4) if worst is not None else None,
        "agree": agree,
        "threshold_pct": DIVERGENCE_WARN_PCT,
        "sources": results,
        "tradingview_url": tv.chart_url(ins.name),
    }


def available_sources(ins: Instrument) -> list[str]:
    return CANDIDATES.get(ins.group, ["yahoo"])
