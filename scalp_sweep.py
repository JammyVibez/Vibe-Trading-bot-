"""Scalp parameter study.

Prepares each instrument once, then replays many parameter combinations over the
same bars. Reports in-sample and out-of-sample expectancy side by side, because a
combination that only wins in-sample is a curve fit, not an edge.

The point is not to find the best number - it is to find out whether ANY coherent
configuration of these setups survives costs at this timeframe.
"""
from __future__ import annotations

import itertools
import warnings

warnings.filterwarnings("ignore")

import pandas as pd

from tradebot import backtest
from tradebot.config import load_config
from tradebot.pipeline import prepare

PROFILE = "scalp"


def prep_all(profile: str = PROFILE):
    cfg = load_config("config.yaml", profile)
    data = []
    for ins in cfg.instruments:
        try:
            df, _ = prepare(cfg, ins)
        except Exception:
            continue
        if len(df) >= 300:
            data.append((ins, df))
    return cfg, data


def run_combo(cfg, data, overrides: dict) -> dict:
    p = dict(cfg.strategy)
    p.update(overrides)
    trades = []
    for ins, df in data:
        trades += backtest.run(df, p, cfg.cost_bps(ins.group), ins.name,
                               profile=PROFILE).trades
    res = backtest.BacktestResult(trades)
    st = res.stats()
    wf = res.walk_forward(0.7)
    return {
        "n": st["trades"],
        "win%": st["win_rate"],
        "exp": st["expectancy_r"],
        "pf": st["profit_factor"],
        "total": st["total_r"],
        "IS": wf["in_sample"]["expectancy_r"],
        "OOS": wf["out_of_sample"]["expectancy_r"],
    }


def main() -> None:
    cfg, data = prep_all()
    print(f"{len(data)} instruments prepared at {cfg.timeframes['entry']}")

    grid = {
        "be_after_tp1": [True, False],
        "tp1_r": [1.0, 1.5, 2.0],
        "tp2_r": [2.0, 3.0],
        "exit_mode": ["fixed", "trail"],
        "setups": [
            ["MOMENTUM_IGNITION", "VWAP_REVERSION", "LIQUIDITY_SWEEP"],
            ["MOMENTUM_IGNITION"],
            ["MOMENTUM_IGNITION", "LIQUIDITY_SWEEP"],
        ],
    }
    keys = list(grid)
    rows = []
    for vals in itertools.product(*(grid[k] for k in keys)):
        o = dict(zip(keys, vals))
        r = run_combo(cfg, data, o)
        rows.append({**o, "setups": "+".join(s[:6] for s in o["setups"]), **r})

    out = pd.DataFrame(rows).sort_values("exp", ascending=False)
    print(out.head(18).to_string(index=False, float_format=lambda x: f"{x:+.3f}"))
    print("\n... worst:")
    print(out.tail(5).to_string(index=False, float_format=lambda x: f"{x:+.3f}"))
    pos = out[(out["exp"] > 0) & (out["IS"] > 0) & (out["OOS"] > 0)]
    print(f"\ncombinations positive in BOTH in-sample and out-of-sample: {len(pos)} / {len(out)}")
    out.to_csv("out/scalp_sweep.csv", index=False)
    print("wrote out/scalp_sweep.csv")


if __name__ == "__main__":
    main()
