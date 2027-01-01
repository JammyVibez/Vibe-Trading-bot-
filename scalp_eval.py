"""Honest evaluation of a profile across the whole universe.

Reports, per instrument: how many trades it produced and its in-sample vs
out-of-sample expectancy. Pooled across instruments for the portfolio view,
because a single instrument over a short window is far too small a sample.

Run:  python3 scalp_eval.py                 # scalp profile (15m)
      python3 scalp_eval.py --profile scalp5m
      python3 scalp_eval.py --profile swing
"""
from __future__ import annotations

import argparse
import warnings

warnings.filterwarnings("ignore")

import pandas as pd

from tradebot import backtest
from tradebot.config import load_config
from tradebot.pipeline import prepare


def evaluate(profile: str, days: int | None = None, split: float = 0.7) -> pd.DataFrame:
    cfg = load_config("config.yaml", profile)
    p = dict(cfg.strategy)
    rows, all_trades = [], []

    for ins in cfg.instruments:
        try:
            df, _ = prepare(cfg, ins, days=days)
        except Exception as exc:
            rows.append({"instrument": ins.name, "bars": 0, "note": str(exc)[:45]})
            continue
        if len(df) < 300:
            rows.append({"instrument": ins.name, "bars": len(df), "note": "insufficient history"})
            continue

        res = backtest.run(df, p, cfg.cost_bps(ins.group), ins.name, profile=profile)
        all_trades += res.trades
        wf = res.walk_forward(split)
        st = res.stats()
        rows.append({
            "instrument": ins.name,
            "bars": len(df),
            "trades": st["trades"],
            "win%": st["win_rate"],
            "exp_R": st["expectancy_r"],
            "total_R": st["total_r"],
            "pf": st["profit_factor"],
            "IS_exp": wf.get("in_sample", {}).get("expectancy_r", 0),
            "OOS_exp": wf.get("out_of_sample", {}).get("expectancy_r", 0),
            "note": "",
        })

    df_out = pd.DataFrame(rows)
    pooled = backtest.BacktestResult(all_trades)
    s = pooled.stats()
    wf = pooled.walk_forward(split)

    print(f"\n{'=' * 92}")
    print(f"PROFILE {profile}   entry {cfg.timeframes['entry']} / bias {cfg.timeframes['trend']}   "
          f"setups {', '.join(p['setups'])}")
    print(f"{'=' * 92}")
    print(df_out.to_string(index=False, float_format=lambda x: f"{x:+.2f}"))

    if s["trades"]:
        print(f"\n  POOLED  n={s['trades']}  win={s['win_rate']}%  "
              f"exp={s['expectancy_r']:+.3f}R  total={s['total_r']:+.1f}R  "
              f"pf={s['profit_factor']}  dd={s['max_dd_r']:.1f}R  hold={s['avg_bars']} bars")
        print(f"  WALK-FORWARD  IS n={wf['in_sample']['trades']} exp={wf['in_sample']['expectancy_r']:+.3f}R"
              f"   |   OOS n={wf['out_of_sample']['trades']} exp={wf['out_of_sample']['expectancy_r']:+.3f}R")
        print("\n  per setup:")
        for k, v in pooled.by("setup").items():
            print(f"    {k:20s} n={v['trades']:4d} win={v['win_rate']:5.1f}% "
                  f"exp={v['expectancy_r']:+.3f}R pf={v['profit_factor']}")
        print("  per side:")
        for k, v in pooled.by("side").items():
            print(f"    {k:20s} n={v['trades']:4d} win={v['win_rate']:5.1f}% "
                  f"exp={v['expectancy_r']:+.3f}R pf={v['profit_factor']}")
    else:
        print("\n  no trades produced - the cost gate or the filters rejected everything")
    return df_out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="scalp")
    ap.add_argument("--days", type=int, default=None)
    ap.add_argument("--split", type=float, default=0.7)
    a = ap.parse_args()
    evaluate(a.profile, a.days, a.split)


if __name__ == "__main__":
    main()
