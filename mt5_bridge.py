"""MetaTrader 5 bridge - run this on YOUR Windows machine, not on the server.

The `MetaTrader5` package only installs on Windows and needs a logged-in terminal,
so it cannot live next to the engine. This script sits beside your terminal, pulls
closed bars for the instruments you have mapped, and pushes them to the engine's
`/api/ingest` endpoint. The engine then treats those bars exactly like any other
feed - same indicators, same setups, same risk, same backtest.

Setup
-----
    pip install MetaTrader5 requests pyyaml

    # in config.yaml, mark the instruments you want fed by MT5:
    #   provider: mt5
    #   mt5_symbol: XAUUSD        # the broker's exact symbol name

    set ENGINE_URL=http://your-engine-host:12000
    set INGEST_TOKEN=the-same-value-you-set-on-the-server

    python mt5_bridge.py                 # push once and exit
    python mt5_bridge.py --loop 300      # push every 5 minutes

Two things worth knowing
------------------------
* Bars are pushed only once they are CLOSED. A forming bar would give the engine a
  truncated range and a collapsed ATR, which is exactly the kind of input that
  produces fake "dead volatility" readings.
* MT5 bar timestamps come back in the broker's server timezone. Set
  `MT5_SERVER_UTC_OFFSET` (hours, e.g. `2` or `3`) so the engine gets true UTC.
  Check it once: a bar stamped 00:00 server time on a 1h chart should line up with
  the hour you expect after the offset is applied.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parent
ENGINE = os.environ.get("ENGINE_URL", "http://127.0.0.1:12000").rstrip("/")
TOKEN = os.environ.get("INGEST_TOKEN", "")
SERVER_UTC_OFFSET = float(os.environ.get("MT5_SERVER_UTC_OFFSET", "0"))

# MT5 timeframe constants, imported lazily so this file stays readable without the package
TF_NAMES = {"5m": "TIMEFRAME_M5", "15m": "TIMEFRAME_M15", "30m": "TIMEFRAME_M30",
            "1h": "TIMEFRAME_H1", "4h": "TIMEFRAME_H4", "1d": "TIMEFRAME_D1"}

# how many bars to send per interval - enough history for every indicator to warm up
BAR_COUNT = {"5m": 20000, "15m": 7000, "30m": 4000, "1h": 6000, "4h": 4000, "1d": 1500}


MS = {"5m": 300_000, "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000,
      "4h": 14_400_000, "1d": 86_400_000}


def base_timeframes(raw: dict) -> list[str]:
    """The timeframe the engine actually fetches, per profile.

    The engine fetches the finest of (entry, trend, 1h) and resamples up, so that is
    what the bridge has to supply. Pushing the entry timeframe instead leaves the
    engine asking for a series the bridge never sent.
    """
    tfs = []
    for prof in (raw.get("profiles") or {}).values():
        tf = prof.get("timeframes") or {}
        pick = min([tf.get("entry", "1h"), tf.get("trend", "1h"), "1h"], key=lambda x: MS[x])
        tfs.append(pick)
    return list(dict.fromkeys(tfs)) or ["1h"]


def load_mt5_instruments(path: Path) -> list[dict]:
    raw = yaml.safe_load(path.read_text())
    intervals = base_timeframes(raw)
    out = []
    for ins in raw.get("instruments", []):
        if ins.get("provider") != "mt5":
            continue
        out.append({
            "name": ins["name"],
            "mt5_symbol": ins.get("mt5_symbol") or ins["symbol"],
            "intervals": intervals,
        })
    return out


def fetch_bars(mt5, symbol: str, interval: str, count: int) -> list[dict]:
    tf = getattr(mt5, TF_NAMES[interval])
    rates = mt5.copy_rates_from_pos(symbol, tf, 0, count + 1)
    if rates is None or len(rates) == 0:
        raise RuntimeError(f"MT5 returned no bars for {symbol} {interval}: {mt5.last_error()}")

    offset = timedelta(hours=SERVER_UTC_OFFSET)
    now = datetime.now(timezone.utc)
    step = MS[interval] // 1000

    bars = []
    for r in rates:
        ts = datetime.fromtimestamp(int(r["time"]), tz=timezone.utc) - offset
        # drop the forming bar
        if (now - ts).total_seconds() < step:
            continue
        bars.append({
            "time": ts.isoformat(),
            "open": float(r["open"]), "high": float(r["high"]),
            "low": float(r["low"]), "close": float(r["close"]),
            "volume": float(r.get("tick_volume", 0)),
        })
    return bars


def push(session: requests.Session, name: str, interval: str, bars: list[dict]) -> None:
    r = session.post(f"{ENGINE}/api/ingest",
                     json={"token": TOKEN, "symbol": name, "interval": interval, "bars": bars},
                     timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"engine rejected {name} {interval}: {r.status_code} {r.text[:200]}")
    d = r.json()
    print(f"  {name:12s} {interval:4s} {d['bars']:6d} bars  last {d['last']}")


def run_once(mt5, session, instruments: list[dict]) -> int:
    sent = 0
    for ins in instruments:
        for interval in dict.fromkeys(ins["intervals"]):
            try:
                bars = fetch_bars(mt5, ins["mt5_symbol"], interval, BAR_COUNT[interval])
                if not bars:
                    print(f"  {ins['name']} {interval}: nothing closed yet, skipped")
                    continue
                push(session, ins["name"], interval, bars)
                sent += 1
            except Exception as exc:
                print(f"  {ins['name']} {interval}: FAILED - {exc}")
    return sent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    ap.add_argument("--loop", type=int, default=0,
                    help="seconds between pushes; 0 = push once and exit")
    ap.add_argument("--check", action="store_true",
                    help="verify the engine is reachable, then exit")
    args = ap.parse_args()

    try:
        import MetaTrader5 as mt5
    except ImportError:
        print("The MetaTrader5 package is Windows-only and is not installed.\n"
              "Run this script on the Windows machine that has MetaTrader 5 open:\n"
              "    pip install MetaTrader5 requests pyyaml", file=sys.stderr)
        return 2

    instruments = load_mt5_instruments(Path(args.config))
    if not instruments:
        print("No instruments with `provider: mt5` in config.yaml. Add mt5_symbol to "
              "the ones you want fed from MetaTrader.", file=sys.stderr)
        return 1

    session = requests.Session()
    try:
        h = session.get(f"{ENGINE}/api/health", timeout=15).json()
        print(f"engine reachable at {ENGINE} ({h.get('time')})")
    except Exception as exc:
        print(f"cannot reach the engine at {ENGINE}: {exc}", file=sys.stderr)
        return 1
    if args.check:
        return 0

    if not mt5.initialize():
        print(f"mt5.initialize() failed: {mt5.last_error()}\n"
              f"Is the MetaTrader 5 terminal running and logged in?", file=sys.stderr)
        return 1

    try:
        print(f"pushing {len(instruments)} instrument(s) from MT5 to {ENGINE}")
        while True:
            started = time.time()
            n = run_once(mt5, session, instruments)
            print(f"pushed {n} series at {datetime.now(timezone.utc):%H:%M:%S}Z")
            if not args.loop:
                return 0
            time.sleep(max(5, args.loop - (time.time() - started)))
    except KeyboardInterrupt:
        return 0
    finally:
        mt5.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
