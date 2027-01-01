"""Parameter research harness.

Evaluates strategy variants on the POOLED portfolio of all instruments, and always
reports in-sample and out-of-sample separately. Pooling matters: per-instrument
optimisation on ~100 trades is how people fool themselves into a curve fit.

Run:  python3 research.py
"""
from __future__ import annotations

import itertools
import warnings
from dataclasses import replace

import pandas as pd

warnings.filterwarnings("ignore")

from tradebot import backtest
from tradebot.config import load_config
from tradebot.pipeline import prepare

TF_COMBOS = [("1h", "4h"), ("4h", "1d"), ("1d", "1d")]
STOP_BUFFERS = [0.5, 1.0, 1.5]
EXITS = [
    ("fixed", 2.0, 2.5, 0.0),
    ("fixed", 3.0, 2.5, 0.0),
    ("trail", 2.0, 2.5, 0.0),
    ("trail", 3.0, 3.0, 0.0),
]
MAX_BARS = {"1h": 40, "4h": 60, "1d": 60}


def pooled_stats(trades) -> dict:
    return backtest._stats(trades)


def walk_forward(trades, split=0.7) -> tuple[dict, dict]:
    ts = sorted(t.entry_time for t in trades)
    if len(ts) < 20:
        return {}, {}
    cut = ts[int(len(ts) * split)]
    return (pooled_stats([t for t in trades if t.entry_time < cut]),
            pooled_stats([t for t in trades if t.entry_time >= cut]))


def main() -> None:
    cfg = load_config()
    frames: dict[tuple, dict] = {}

    for etf, ttf in TF_COMBOS:
        print(f"preparing {etf}/{ttf} ...", flush=True)
        for ins in cfg.instruments:
            tf = dict(cfg.timeframes)
            tf["entry"], tf["trend"] = etf, ttf
            local = replace(cfg, raw={**cfg.raw, "timeframes": tf})
            try:
                df, _ = prepare(local, ins)
            except Exception as exc:
                print(f"  skip {ins.name}: {exc}")
                continue
            frames[(etf, ttf, ins.symbol)] = {"df": df, "ins": ins}

    rows = []
    for (etf, ttf), stop, (mode, tp2, trail, _be) in itertools.product(
            TF_COMBOS, STOP_BUFFERS, EXITS):
        p = dict(cfg.strategy)
        p.update({"stop_buffer_atr": stop, "exit_mode": mode, "tp2_r": tp2,
                  "trail_atr_mult": trail or 2.5, "max_bars_in_trade": MAX_BARS[etf]})
        trades, per = [], {}
        for (e, t, sym), meta in frames.items():
            if (e, t) != (etf, ttf):
                continue
            ins = meta["ins"]
            res = backtest.run(meta["df"], p, cfg.cost_bps(ins.group), ins.name)
            trades += res.trades
            if res.trades:
                per[ins.name] = res.stats()
        if not trades:
            continue
        is_, oos = walk_forward(trades)
        rows.append({
            "tf": f"{etf}/{ttf}", "stop": stop, "exit": f"{mode} tp2={tp2}",
            "n": is_.get("trades", 0) + oos.get("trades", 0),
            "is_n": is_.get("trades", 0), "is_exp": is_.get("expectancy_r", 0),
            "oos_n": oos.get("trades", 0), "oos_exp": oos.get("expectancy_r", 0),
            "all_exp": pooled_stats(trades)["expectancy_r"],
            "all_pf": pooled_stats(trades)["profit_factor"],
            "dd": pooled_stats(trades)["max_dd_r"],
            "pos_instr": sum(1 for v in per.values() if v["expectancy_r"] > 0),
            "n_instr": len(per),
        })

    df = pd.DataFrame(rows).sort_values("oos_exp", ascending=False)
    pd.set_option("display.width", 200, "display.max_rows", 100)
    print("\n=== pooled portfolio, sorted by out-of-sample expectancy ===")
    print(df.to_string(index=False, float_format=lambda x: f"{x:+.3f}"))
    df.to_csv("out/research_sweep.csv", index=False)
    print("\nwrote out/research_sweep.csv")


if __name__ == "__main__":
    main()
