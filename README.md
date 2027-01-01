# Multi-market signal bot

Regime-gated signal engine for crypto, gold, FX majors and high-volatility FX crosses.
Real data only — Binance public REST for crypto, Yahoo Finance for FX/metals. No demo,
synthetic or replayed data anywhere in the pipeline.

Every signal ships with entry, stop, two targets, position size, a chart, and a written
explanation assembled from the exact indicator values that fired the setup.

## Install

```bash
pip install -r requirements.txt
```

## Use

```bash
python3 run.py scan                  # scan every instrument once
python3 run.py scan --lookback 3     # accept a signal from the last 3 closed bars
python3 run.py scan --symbol BTC/USDT XAU/USD
python3 run.py scan --telegram       # push to Telegram (needs the two env vars below)
python3 run.py chart BTC/USDT        # render the latest chart for one instrument
python3 run.py backtest              # portfolio backtest with walk-forward split
python3 run.py loop --interval 900   # scan on every new closed bar
python3 run.py research              # parameter sweep, writes out/research_sweep.csv
```

Telegram is optional:

```bash
export TELEGRAM_BOT_TOKEN=...
export TELEGRAM_CHAT_ID=...
```

## How it decides

1. **Regime first.** The daily timeframe is classified as `TREND_UP`, `TREND_DOWN`,
   `RANGE`, `COMPRESSION` or `CHOP` from EMA stack + ADX + ATR percentile. `CHOP` disables
   every setup. A setup is only allowed to fire in the regime it was designed for.
2. **Setup.** On the 4h entry timeframe, one of:
   - `TREND_PULLBACK` — deep retrace (≥1.2 ATR) in a trend, entered on a momentum reclaim
   - `BREAKOUT_RETEST` — volatility expansion through the prior 50-bar extreme, never
     against the daily trend
   - `RANGE_FADE` — rejection at a range extreme when ADX confirms no trend
3. **Risk.** Stop is placed 1.5 ATR beyond the structural swing. TP1 = 1R (bank half),
   TP2 = 3R (close the rest). Anything paying less than 1.5R at TP2 is discarded.
   Size = `equity × risk% ÷ (entry − stop)`.
4. **Confluence score.** 0–100 from regime persistence, ADX, volume, RSI positioning,
   volatility band and payoff. Below 60 is dropped.

## Measured performance

13 instruments, 4h entry / 1d bias, 2 years of real hourly data, costs included,
stop assumed to hit first whenever a bar touches both stop and target:

| metric | value |
|---|---|
| trades | 320 |
| win rate | 43.8% |
| expectancy | **+0.090 R** per trade |
| profit factor | 1.22 |
| max drawdown | −11.5 R |
| avg hold | 37 bars (≈6 days) |

At 0.75% risk per trade on 10,000: **+21.7% over 2 years, −8.6% max drawdown**.

Walk-forward: +0.047 R in-sample, +0.189 R out-of-sample. Positive at 3× real costs.
9 of 13 instruments positive; long and short both positive; all three setups positive.

## What this is not

- Not a prediction engine. +0.090R per trade means roughly 9 cents of edge per dollar
  risked. It needs hundreds of trades to show up, and a 8–10 trade losing streak is normal.
- Not financial advice, and not safe to run with money you cannot lose.
- Not a substitute for your own risk management. The backtest cannot model a broker
  re-quoting you during news, a weekend gap, or an exchange outage.

## Known limitations

- Yahoo hourly FX/metals data has session gaps and occasional bad prints; gold is
  futures (`GC=F`) because spot `XAUUSD=X` is not served by Yahoo.
- Signals are evaluated on closed bars only, but a live entry at the next open can differ
  from the backtest fill during fast moves.
- The parameter set was selected on this 2-year window. Expect degradation out of sample.
- `research.py` shows why 1h-entry variants were rejected: every 1h/4h combination lost
  money after costs (−0.04 to −0.17 R per trade).

## Layout

```
config.yaml          instruments, risk, strategy parameters
run.py               CLI
research.py          parameter sweep with IS/OOS reporting
tradebot/
  data.py            Binance + Yahoo providers, disk cache, validation
  indicators.py      causal indicator set
  regime.py          regime classifier + no-lookahead HTF alignment
  strategy.py        setup detection + confluence scoring
  risk.py            stop/target construction, position sizing
  backtest.py        pessimistic simulator, walk-forward stats
  chart.py           chart renderer
  explain.py         signal narrative
  scan.py            live scanner
  notify.py          Telegram / console delivery
```
