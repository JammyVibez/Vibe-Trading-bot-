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
python3 server.py                    # dashboard + API on http://0.0.0.0:12000
python3 timeframe_ladder.py          # does the edge survive faster bars? writes out/ladder_*.csv
```

Profiles are selected with `--profile`:

```bash
python3 run.py scan --profile swing      # 4h entry / 1d bias  (validated)
python3 run.py scan --profile scalp      # 15m entry / 1h bias (NOT validated)
python3 run.py scan --profile scalp5m    # 5m entry / 15m bias (NOT validated)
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

## The dashboard

`python3 server.py` serves a FastAPI backend plus a static frontend on port 12000.

| tab | what it shows |
|---|---|
| Signals | one card per instrument: side, setup, entry/stop/TP1/TP2, R:R, cost as % of 1R, confidence, and the reason the setup did not fire when it did not |
| Backtest | pooled stats, walk-forward split, equity curve, breakdown by setup / side / instrument |
| Cost gate | round-trip cost as a share of each instrument's own 1R, and whether it passes the gate |

Clicking a signal opens a panel with the rendered chart, the confluence list and the full
Telegram-style narrative. Each profile carries a banner stating its measured expectancy,
so a profile that loses money says so on the page rather than looking equally trustworthy.

API: `/api/scan`, `/api/backtest`, `/api/chart`, `/api/explain`, `/api/costs`, `/api/profiles`.

## Deploy

Three ways, pick one.

**Docker (recommended).** Needs the cache and out volumes so market data and charts
survive a rebuild:

```bash
cp .env.example .env          # fill in Telegram / ingest secrets (optional)
docker compose -f deploy/docker-compose.yml up -d --build
docker compose -f deploy/docker-compose.yml logs -f
```

The container has a healthcheck on `/api/health` and `restart: unless-stopped`.

**systemd (VPS).**

```bash
sudo useradd -r -s /usr/sbin/nologin signaldesk
sudo mkdir -p /opt/signal-desk && sudo chown signaldesk /opt/signal-desk
# copy the repo to /opt/signal-desk, create .env there, then:
sudo cp deploy/signal-desk.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now signal-desk
```

**No init system (sandboxes, containers, PaaS).** `deploy/run.sh` is a supervisor that
restarts the engine on crash with a capped backoff:

```bash
./deploy/run.sh                 # foreground
setsid nohup ./deploy/run.sh > logs/supervisor.log 2>&1 < /dev/null &
```

Environment:

| variable | purpose |
|---|---|
| `PORT` | listen port, default 12000 |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | enable signal push |
| `INGEST_TOKEN` | shared secret for `POST /api/ingest` from the MT5 bridge |
| `MT5_SERVER_UTC_OFFSET` | broker server timezone, used by the bridge only |

The engine has no database. State is `cache/` (market data, self-healing) and `out/`
(charts, signal JSON). Both can be deleted at any time; the next scan refetches.

## Data sources

Four feeds, all real, all public. Which ones a given instrument can use depends on what
actually covers it.

| source | covers | auth | notes |
|---|---|---|---|
| Binance | crypto | none | `data-api.binance.vision` then `api.binance.com` |
| Bybit | crypto | none | v5 klines, paginated. **Geo-blocked in some regions at the CDN** |
| Yahoo | FX, metals, indices | none | spot FX is fine; `GC=F` is gold *futures*, not spot |
| TradingView | discovery + independent technicals | none | screener only, no historical OHLC |
| Deriv | synthetic volatility indices | none | websocket; Cloudflare-blocks some hosts |
| MT5 | whatever your broker offers | bridge token | see below |

### TradingView is used for discovery, not prices

TradingView has no public OHLC endpoint, so it does two jobs instead:

1. **Volatility screener** (`/api/screener`). Ranks liquid pairs by TradingView's own
   daily volatility, filtered by exchange and minimum volume. Without those filters the
   ranking is dominated by wrapped tokens and dead pairs with absurd numbers.
2. **Independent technical read.** `Recommend.All` is TradingView's aggregate rating on
   a -1..+1 scale. It is a second opinion on our setups, computed by someone else.

It also reaches exchanges that block this host — Bybit prices come through TradingView
even when the Bybit API itself is unreachable.

### Feed agreement

`/api/sources` pulls the latest close from every feed that covers an instrument and
reports the spread. A single stale or mis-scaled print is enough to fire a setup that
does not exist, so disagreement is shown rather than hidden.

Live example, and it caught something real:

```
XAU/USD   yahoo 3,588.90  +0.151%
          tradingview 3,578.07  -0.151%
```

That 0.15% gap is not noise: Yahoo's `GC=F` is gold **futures**, TradingView's
`OANDA:XAUUSD` is **spot**. Levels computed from one and traded on the other are off by
the basis. If you trade spot gold, set `XAU/USD` to a spot symbol in `config.yaml`.

Bybit and MT5 report `unavailable` here rather than substituting another feed's data.

### Enabling Bybit

The provider is implemented and works, but this sandbox is CloudFront-blocked:

```
Bybit unreachable for BTCUSDT 4h: blocked at the CDN before reaching the API
```

On a VPS outside the blocked region, point an instrument at it:

```yaml
- name: BTC/USDT
  symbol: BTCUSDT
  provider: bybit
  group: crypto
```

## Brokers: MetaTrader 5 and Deriv

**MT5.** The `MetaTrader5` package is Windows-only and needs a logged-in terminal, so it
cannot run where the engine runs. Instead, `mt5_bridge.py` runs on your Windows machine:

```bash
pip install MetaTrader5 requests pyyaml
set ENGINE_URL=http://your-engine:12000
set INGEST_TOKEN=<same value as on the server>
python mt5_bridge.py --loop 300
```

It pulls closed bars for every instrument marked `provider: mt5` in `config.yaml`, and
POSTs them to `/api/ingest`. The engine then treats those bars like any other feed - same
indicators, same setups, same risk, same backtest. The bridge supplies the timeframe the
engine actually fetches (the finest of entry/trend/1h), not the entry timeframe, because
that is what `prepare()` asks for. Bars are pushed only once closed, and
`MT5_SERVER_UTC_OFFSET` corrects for the broker's server timezone.

**Deriv.** The WebSocket adapter is implemented and used for the four Volatility indices.
`ws.derivws.com` is behind Cloudflare and returns HTTP 530 from some hosts (including this
sandbox). It works from a normal network; when it is blocked the dashboard shows the
reason instead of silently reporting "no signal".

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

## Intraday does not validate - the evidence

The 5m and 15m profiles exist, are wired to real data and produce real signals, but
**they lose money in backtest and must not be traded live.** This is not a tuning
failure that one more parameter will fix; it is a cost problem.

Round-trip cost (spread + fees + slippage, charged both sides) as a share of one 1R,
where 1R is a 1-ATR stop:

| timeframe | FX majors | gold | crypto |
|---|---|---|---|
| 5m | 27-56% of 1R | ~12% | ~4% |
| 15m | 19-34% of 1R | ~7% | ~2% |
| 4h | 1-3% of 1R | ~1% | ~1% |

When the spread is a third of your stop distance, the setup has to be right far more
than half the time just to break even. Nothing tested clears that bar.

Every configuration tried, all on real data, costs charged both sides:

| entry / bias | setup family | trades | expectancy | in-sample | out-of-sample |
|---|---|---|---|---|---|
| 5m / 15m | scalp (3 setups) | 858 | −0.174 R | −0.168 | −0.186 |
| 15m / 1h | scalp (3 setups) | 851 | −0.113 R | −0.139 | −0.053 |
| 30m / 4h | scalp (3 setups) | 508 | −0.221 R | −0.251 | −0.151 |
| 5m / 15m | session breakout | 1143 | −0.064 R | −0.069 | −0.054 |
| 15m / 1h | session breakout | 819 | −0.120 R | −0.147 | −0.055 |
| 5m / 15m | swing setups | 864 | −0.056 R | −0.079 | −0.003 |
| 15m / 1h | swing setups | 384 | +0.045 R | +0.105 | **−0.094** |
| 30m / 4h | swing setups | 111 | +0.047 R | +0.261 | **−0.437** |
| 1h / 4h | swing setups | 1441 | −0.055 R | −0.071 | −0.020 |
| **4h / 1d** | **swing setups** | **320** | **+0.090 R** | **+0.047** | **+0.189** |

The 15m and 30m rows are the trap: they look positive pooled, but flip hard negative out
of sample on small samples. Only 4h/1d is positive in both halves, and it is the only
one that survives a 3x cost multiplier.

A 72-combination sweep over exit structure (break-even after TP1, TP1 at 1.0/1.5/2.0R,
TP2 at 2.0/3.0R, fixed vs trailing) found **zero** combinations positive in both halves.
The exit is not the problem - the entries cannot pay for their own costs.

Shorts are consistently less bad than longs intraday (15m: short −0.000 R vs long
−0.227 R), which is a sample-period trend bias, not an edge you can rely on.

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
- Deriv's WebSocket (`ws.derivws.com`) is blocked from some hosts by Cloudflare (HTTP 530).
  The four Volatility indices will show a feed error there; they work from a normal network.
  Nothing else in the system depends on Deriv.
- MetaTrader 5 is Windows-only and needs broker credentials, so it cannot run in this
  container. `mt5_bridge.py` is the local script you run on your own Windows machine next
  to the terminal; it pulls bars over the MT5 Python API and posts them to the engine.
- Yahoo intraday history is only ~60 days, so intraday backtests are short. That is another
  reason not to trust the intraday numbers even before the cost problem.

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
server.py            FastAPI backend for the dashboard
web/                 dashboard frontend (no build step)
mt5_bridge.py        local Windows bridge: MT5 bars -> /api/ingest
timeframe_ladder.py  edge vs timeframe study
scalp_sweep.py       72-combination exit-structure sweep
cost_probe.py        cost-as-share-of-1R measurement
```
