"""Live scanning: prepare each instrument, look for a fresh signal, explain it."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from . import chart, explain, notify
from .config import ROOT, Config, Instrument
from .pipeline import prepare
from .strategy import Signal, latest, ordinal

OUT = ROOT / "out"


@dataclass
class ScanRow:
    instrument: Instrument
    signal: Signal | None = None
    profile: str = ""
    regime: str = ""
    adx: float = 0.0
    atr_pct: float = 0.0
    close: float = 0.0
    note: str = ""
    chart_path: Path | None = None
    error: str = ""
    bars_ago: int = 0


def _last_state(df: pd.DataFrame) -> dict:
    row = df.iloc[-1]
    return {
        "regime": str(row.get("htf_regime", "")),
        "adx": float(row["adx"]) if np.isfinite(row["adx"]) else 0.0,
        "atr_pct": float(row["atr_pct"]) if np.isfinite(row["atr_pct"]) else 0.0,
        "close": float(row["close"]),
    }


def scan(cfg: Config, days: int | None = None, refresh_hours: float = 1.0,
         lookback: int = 1, charts: bool = True, send: bool = False,
         only: list[str] | None = None) -> list[ScanRow]:
    rows: list[ScanRow] = []
    for ins in cfg.instruments:
        if only and ins.name not in only and ins.symbol not in only:
            continue
        try:
            df, _ = prepare(cfg, ins, days, refresh_hours)
        except Exception as exc:
            rows.append(ScanRow(ins, error=str(exc)[:120]))
            continue
        if len(df) < 250:
            rows.append(ScanRow(ins, error=f"only {len(df)} bars of history"))
            continue

        st = _last_state(df)
        row = ScanRow(ins, profile=cfg.active_profile, regime=st["regime"],
                      adx=st["adx"], atr_pct=st["atr_pct"], close=st["close"])
        sig = latest(df, cfg.strategy, ins.name, lookback=lookback,
                     cost_bps=cfg.cost_bps(ins.group),
                     profile=cfg.active_profile)
        if sig is None:
            row.note = _why_not(st, cfg)
            rows.append(row)
            continue

        row.signal = sig
        row.bars_ago = int(len(df) - 1 - sig.index)
        if charts:
            try:
                row.chart_path = chart.render(
                    sig, df, ins, OUT / "charts" / f"{ins.cache_key}_{sig.side}_{sig.setup}.png",
                    digits=ins.digits)
            except Exception as exc:
                row.note = f"chart failed: {exc}"
        text = explain.format_signal(sig, ins, cfg)
        (OUT / "signals").mkdir(parents=True, exist_ok=True)
        (OUT / "signals" / f"{ins.cache_key}_{sig.time:%Y%m%d_%H%M}.txt").write_text(text)
        if send:
            notify.send_text(cfg, text)
            if row.chart_path:
                notify.send_photo(cfg, row.chart_path,
                                  f"{ins.name} {sig.side.upper()} {sig.setup}")
        rows.append(row)
    return rows


def _why_not(st: dict, cfg: Config) -> str:
    p = cfg.strategy
    reg = st["regime"]
    if st["atr_pct"] > p["max_atr_percentile"]:
        return f"volatility at the {ordinal(st['atr_pct'])} percentile - too extreme to enter"
    if st["atr_pct"] < p["min_atr_percentile"]:
        return f"volatility at the {ordinal(st['atr_pct'])} percentile - dead flat, no move to catch"
    if reg == "CHOP":
        return "regime is CHOP - no trend, no range, so every setup is disabled"
    return f"regime {reg}, but no setup trigger on the last bar"


def report(rows: list[ScanRow]) -> str:
    lines = ["", "SCAN RESULT", "=" * 78]
    hits = [r for r in rows if r.signal]
    for r in rows:
        if r.error:
            lines.append(f"  {r.instrument.name:10s} ERROR  {r.error}")
        elif r.signal:
            s = r.signal
            lines.append(f"  {r.instrument.name:10s} >>> {s.side.upper():5s} {s.setup:16s} "
                         f"conf {s.confidence:3d}  entry {s.levels.entry:.{r.instrument.digits}f}  "
                         f"SL {s.levels.sl:.{r.instrument.digits}f}")
        else:
            lines.append(f"  {r.instrument.name:10s} {r.regime:12s} adx {r.adx:4.1f} "
                         f"vol {r.atr_pct:3.0f}pct  - {r.note}")
    lines.append("=" * 78)
    lines.append(f"  {len(hits)} live signal(s) across {len(rows)} instruments")
    return "\n".join(lines)
