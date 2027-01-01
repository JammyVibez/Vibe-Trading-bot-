#!/usr/bin/env python3
"""Signal bot CLI.

  python3 run.py scan                 live scan across all instruments
  python3 run.py scan --telegram      same, but push to Telegram
  python3 run.py scan --symbol BTC/USDT
  python3 run.py backtest             portfolio backtest with walk-forward
  python3 run.py chart BTC/USDT       render the latest chart for one instrument
  python3 run.py research             parameter sweep (slow)
"""
from __future__ import annotations

import argparse
import warnings

warnings.filterwarnings("ignore")

from tradebot import backtest, chart, explain
from tradebot.config import ROOT, load_config
from tradebot.pipeline import prepare
from tradebot import scan as scanner
from tradebot.strategy import latest

OUT = ROOT / "out"


def cmd_scan(args) -> int:
    cfg = load_config(profile=args.profile)
    rows = scanner.scan(cfg, days=args.days, refresh_hours=args.refresh,
                        lookback=args.lookback, charts=not args.no_charts,
                        send=args.telegram, only=args.symbol)
    print(scanner.report(rows))
    for row in rows:
        if row.signal is None:
            continue
        print("\n" + "=" * 78)
        print(explain.format_signal(row.signal, row.instrument, cfg))
        if row.chart_path:
            print(f"\n  chart -> {row.chart_path.relative_to(ROOT)}")
    return 0


def cmd_backtest(args) -> int:
    cfg = load_config(profile=args.profile)
    p = dict(cfg.strategy)
    trades, per = [], {}
    for ins in cfg.instruments:
        df, _ = prepare(cfg, ins, days=args.days, refresh_hours=args.refresh)
        res = backtest.run(df, p, cfg.cost_bps(ins.group), ins.name)
        trades += res.trades
        per[ins.name] = res.stats()

    pooled = backtest.BacktestResult(trades)
    s = pooled.stats()
    wf = pooled.walk_forward(args.split)
    risk = float(cfg.account["risk_per_trade_pct"])
    equity = float(cfg.account["equity"])

    print("\n" + "=" * 78)
    print("PORTFOLIO BACKTEST - real data, costs included, stop assumed first on ambiguous bars")
    print("=" * 78)
    print(f"  instruments       {len(cfg.instruments)}")
    print(f"  trades            {s['trades']}")
    print(f"  win rate          {s['win_rate']}%")
    print(f"  expectancy        {s['expectancy_r']:+.3f} R per trade")
    print(f"  total             {s['total_r']:+.1f} R")
    print(f"  profit factor     {s['profit_factor']}")
    print(f"  max drawdown      {s['max_dd_r']:.1f} R")
    print(f"  avg hold          {s['avg_bars']} bars")

    print(f"\n  at {risk}% risk per trade on {equity:,.0f}:")
    print(f"    net return        {s['total_r'] * risk:+.1f}% of account")
    print(f"    max drawdown      {s['max_dd_r'] * risk:.1f}% of account")
    print(f"    edge per trade    {s['expectancy_r'] * risk:+.3f}% of account")

    print(f"\n  WALK-FORWARD (split at {wf['split_at']})")
    for key in ("in_sample", "out_of_sample"):
        w = wf[key]
        print(f"    {key:14s} n={w['trades']:3d}  win={w['win_rate']:5.1f}%  "
              f"exp={w['expectancy_r']:+.3f}R  pf={w['profit_factor']}")

    print("\n  PER INSTRUMENT")
    for name, v in sorted(per.items(), key=lambda kv: -kv[1]["expectancy_r"]):
        print(f"    {name:10s} n={v['trades']:3d}  win={v['win_rate']:5.1f}%  "
              f"exp={v['expectancy_r']:+.3f}R  tot={v['total_r']:+7.2f}R  pf={v['profit_factor']}")

    print("\n  PER SETUP")
    for name, v in pooled.by("setup").items():
        print(f"    {name:16s} n={v['trades']:3d}  win={v['win_rate']:5.1f}%  "
              f"exp={v['expectancy_r']:+.3f}R  pf={v['profit_factor']}")

    print("\n  PER SIDE")
    for name, v in pooled.by("side").items():
        print(f"    {name:6s} n={v['trades']:3d}  win={v['win_rate']:5.1f}%  "
              f"exp={v['expectancy_r']:+.3f}R")
    return 0


def cmd_chart(args) -> int:
    cfg = load_config(profile=args.profile)
    ins = cfg.instrument(args.symbol)
    df, _ = prepare(cfg, ins, days=args.days, refresh_hours=args.refresh)
    sig = latest(df, cfg.strategy, ins.name, lookback=args.lookback)
    if sig is None:
        print(f"{ins.name}: no signal in the last {args.lookback} closed bars")
        return 1
    path = chart.render(sig, df, ins,
                        OUT / "charts" / f"{ins.cache_key}_{sig.side}_{sig.setup}.png",
                        digits=ins.digits)
    print(explain.format_signal(sig, ins, cfg))
    print(f"\n  chart -> {path.relative_to(ROOT)}")
    return 0


def cmd_loop(args) -> int:
    """Scan on every new closed bar. Cheap enough to just poll on an interval."""
    import time
    from datetime import datetime, timezone

    cfg = load_config(profile=args.profile)
    tf = cfg.timeframes["entry"]
    step = {"1h": 3600, "4h": 14400, "1d": 86400}[tf]
    print(f"looping every {args.interval}s on {tf} bars - ctrl-c to stop")
    last_bar = None
    while True:
        try:
            now = int(datetime.now(timezone.utc).timestamp())
            bar = now - (now % step)
            if bar != last_bar:
                last_bar = bar
                rows = scanner.scan(cfg, refresh_hours=0.0, lookback=1,
                                    charts=not args.no_charts, send=args.telegram)
                print(f"\n[{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC] "
                      f"{datetime.fromtimestamp(bar, timezone.utc):%H:%M} bar closed")
                print(scanner.report(rows))
                for row in rows:
                    if row.signal:
                        print(explain.format_signal(row.signal, row.instrument, cfg))
            time.sleep(args.interval)
        except KeyboardInterrupt:
            print("\nstopped")
            return 0


def cmd_research(args) -> int:
    import research
    research.main()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Multi-market signal bot")
    sub = ap.add_subparsers(dest="cmd", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--days", type=int, default=None, help="history depth")
    common.add_argument("--profile", default=None,
                        help="swing (4h/1d, validated), scalp (15m/1h), scalp5m (5m/15m)")
    common.add_argument("--refresh", type=float, default=1.0,
                        help="cache freshness in hours (0 forces refetch)")

    sc = sub.add_parser("scan", parents=[common], help="live scan")
    sc.add_argument("--telegram", action="store_true", help="push signals to Telegram")
    sc.add_argument("--no-charts", action="store_true")
    sc.add_argument("--lookback", type=int, default=1,
                    help="accept a signal from any of the last N closed bars")
    sc.add_argument("--symbol", nargs="*", default=None, help="limit to these instruments")
    sc.set_defaults(func=cmd_scan)

    bt = sub.add_parser("backtest", parents=[common], help="portfolio backtest")
    bt.add_argument("--split", type=float, default=0.7, help="walk-forward split point")
    bt.set_defaults(func=cmd_backtest)

    ch = sub.add_parser("chart", parents=[common], help="render a chart")
    ch.add_argument("symbol", help="instrument name or symbol, e.g. BTC/USDT")
    ch.add_argument("--lookback", type=int, default=2)
    ch.set_defaults(func=cmd_chart)

    lp = sub.add_parser("loop", help="scan continuously on each new bar")
    lp.add_argument("--interval", type=int, default=900, help="poll seconds")
    lp.add_argument("--telegram", action="store_true")
    lp.add_argument("--no-charts", action="store_true")
    lp.set_defaults(func=cmd_loop)

    rs = sub.add_parser("research", help="parameter sweep")
    rs.set_defaults(func=cmd_research)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
