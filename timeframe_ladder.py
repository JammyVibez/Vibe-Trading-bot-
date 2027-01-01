"""Timeframe ladder: does the edge survive as you speed up?

Runs the SAME setup families at every entry timeframe, so the only thing changing
is bar length and therefore how much of each 1R the spread eats. This separates
"my scalp setups are wrong" from "this timeframe cannot pay for its own costs".

Each timeframe uses the most history its feed allows, which is what you would
actually trade on: 60 days for 5m-30m (Yahoo intraday limit), 2 years for 1h-4h.
"""
from __future__ import annotations

import copy
import warnings

warnings.filterwarnings("ignore")

import pandas as pd

from tradebot import backtest
from tradebot.config import load_config
from tradebot.pipeline import prepare

LADDER = [
    ("5m", "15m", 60),
    ("15m", "1h", 60),
    ("30m", "4h", 60),
    ("1h", "4h", 730),
    ("4h", "1d", 730),
]


def run_ladder(setup_family: str) -> pd.DataFrame:
    base = load_config("config.yaml", "swing" if setup_family == "swing" else "scalp")
    rows = []
    for entry, trend, days in LADDER:
        raw = copy.deepcopy(base.raw)
        prof = raw["profiles"]["swing" if setup_family == "swing" else "scalp"]
        prof["timeframes"] = {"entry": entry, "trend": trend, "history_days": days}
        cfg = load_config("config.yaml", "swing" if setup_family == "swing" else "scalp")
        cfg.raw = raw
        p = dict(cfg.strategy)

        trades, errs = [], 0
        for ins in cfg.instruments:
            try:
                df, _ = prepare(cfg, ins, days=days)
            except Exception:
                errs += 1
                continue
            if len(df) < 300:
                errs += 1
                continue
            trades += backtest.run(df, p, cfg.cost_bps(ins.group), ins.name,
                                   profile=setup_family).trades
        res = backtest.BacktestResult(trades)
        st = res.stats()
        wf = res.walk_forward(0.7)
        rows.append({
            "entry": entry, "bias": trend, "days": days, "n": st["trades"],
            "win%": st["win_rate"], "exp_R": st["expectancy_r"],
            "pf": st["profit_factor"], "IS": wf["in_sample"]["expectancy_r"],
            "OOS": wf["out_of_sample"]["expectancy_r"], "skipped": errs,
        })
    return pd.DataFrame(rows)


def main() -> None:
    for fam in ("swing", "scalp"):
        print(f"\n{'=' * 96}")
        print(f"SETUP FAMILY: {fam}")
        print(f"{'=' * 96}")
        df = run_ladder(fam)
        print(df.to_string(index=False, float_format=lambda x: f"{x:+.3f}"))
        df.to_csv(f"out/ladder_{fam}.csv", index=False)
    print("\nPositive in BOTH IS and OOS is the only column that matters.")


if __name__ == "__main__":
    main()
