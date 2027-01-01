"""Real market data. Binance public REST for crypto, Yahoo Finance for FX/metals/indices.

No synthetic or demo data anywhere: every bar here comes from a live public endpoint
and is cached on disk so repeated backtests are reproducible.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

from .config import ROOT, Instrument

CACHE = ROOT / "cache"
CACHE.mkdir(exist_ok=True)
# MT5 bars live apart from the shared cache: the cache is keyed by instrument, so
# writing bridge data there would let one provider silently overwrite another's file.
MT5_CACHE = CACHE / "mt5"
MT5_CACHE.mkdir(exist_ok=True)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122 Safari/537.36"
BINANCE_HOSTS = ["https://data-api.binance.vision", "https://api.binance.com"]
OHLCV = ["open", "high", "low", "close", "volume"]
INTERVAL_MS = {
    "1m": 60_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
    "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000, "1d": 86_400_000,
}
# pandas wants offsets, not broker interval names
PANDAS_FREQ = {"1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min",
               "1h": "1h", "2h": "2h", "4h": "4h", "1d": "1D"}


def tf_delta(interval: str) -> pd.Timedelta:
    return pd.Timedelta(milliseconds=INTERVAL_MS[interval])


def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept": "application/json"})
    return s


# --------------------------------------------------------------------------- binance
def _binance_klines(session: requests.Session, symbol: str, interval: str,
                    start_ms: int, end_ms: int) -> list[list]:
    rows: list[list] = []
    cursor = start_ms
    step = INTERVAL_MS[interval]  # already milliseconds
    last_err: Exception | None = None
    for host in BINANCE_HOSTS:
        rows.clear()
        cursor = start_ms
        try:
            while cursor < end_ms:
                resp = session.get(f"{host}/api/v3/klines", params={
                    "symbol": symbol, "interval": interval,
                    "startTime": cursor, "endTime": end_ms, "limit": 1000,
                }, timeout=25)
                resp.raise_for_status()
                batch = resp.json()
                if not batch:
                    break
                rows.extend(batch)
                cursor = batch[-1][0] + step
                if len(batch) < 1000:
                    break
            if rows:
                return rows
        except Exception as exc:  # try next host
            last_err = exc
    raise RuntimeError(f"binance fetch failed for {symbol}: {last_err}")


def fetch_binance(ins: Instrument, interval: str, days: int) -> pd.DataFrame:
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=days)
    session = _session()
    rows = _binance_klines(session, ins.symbol, interval,
                           int(start.timestamp() * 1000), int(end.timestamp() * 1000))
    df = pd.DataFrame(rows, columns=[
        "open_time", "open", "high", "low", "close", "volume", "close_time",
        "qav", "trades", "tbb", "tbq", "ignore"])
    df["ts"] = pd.to_datetime(df["open_time"], unit="ms", utc=True)
    for col in OHLCV:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["trades"] = pd.to_numeric(df["trades"], errors="coerce")
    return df.set_index("ts")[OHLCV + ["trades"]].sort_index()


# --------------------------------------------------------------------------- bybit
BYBIT_HOSTS = ["https://api.bybit.com", "https://api.bytick.com"]
# Bybit takes bare minute counts, not the interval names we use elsewhere
BYBIT_INTERVAL = {"1m": "1", "5m": "5", "15m": "15", "30m": "30",
                  "1h": "60", "2h": "120", "4h": "240", "1d": "D"}


def fetch_bybit(ins: Instrument, interval: str, days: int) -> pd.DataFrame:
    """Bybit public v5 klines. No key needed; some regions are CloudFront-blocked."""
    symbol = ins.symbol.replace("/", "").replace("-", "")
    end = datetime.now(timezone.utc)
    start_ms = int((end - timedelta(days=days)).timestamp() * 1000)
    cursor = int(end.timestamp() * 1000)

    session = _session()
    rows: list[list] = []
    last_err: Exception | None = None
    while cursor > start_ms:
        batch = None
        for host in BYBIT_HOSTS:
            try:
                resp = session.get(
                    f"{host}/v5/market/kline",
                    params={"category": "spot", "symbol": symbol,
                            "interval": BYBIT_INTERVAL[interval], "end": cursor, "limit": 1000},
                    timeout=30,
                )
                try:
                    payload = resp.json()
                except ValueError:
                    # the CDN answers with HTML/plain text when it blocks a region
                    raise RuntimeError(
                        "blocked at the CDN before reaching the API (Bybit restricts "
                        "some regions)")
                if payload.get("retCode") != 0:
                    raise RuntimeError(payload.get("retMsg") or "bybit error")
                batch = payload["result"]["list"]
                break
            except Exception as exc:  # geo-block, rate limit, transient 5xx
                last_err = exc
                continue
        if batch is None:
            raise RuntimeError(
                f"Bybit unreachable for {symbol} {interval}: {last_err}. It works from a "
                f"normal network or a VPS outside the blocked region.")
        rows.extend(batch)
        oldest = min(int(r[0]) for r in batch)
        if oldest >= cursor or len(batch) < 2:
            break
        cursor = oldest - 1

    if not rows:
        raise RuntimeError(f"Bybit returned no bars for {symbol} {interval}")

    df = pd.DataFrame(rows, columns=["open_time", "open", "high", "low", "close", "volume", "turnover"])
    df["ts"] = pd.to_datetime(df["open_time"].astype("int64"), unit="ms", utc=True)
    for col in OHLCV:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.set_index("ts")[OHLCV].sort_index()
    df = df[~df.index.duplicated(keep="last")]
    return df[df.index >= pd.Timestamp(start_ms, unit="ms", tz="UTC")]


# --------------------------------------------------------------------------- yahoo
def fetch_yahoo(ins: Instrument, interval: str, days: int) -> pd.DataFrame:
    rng = f"{days}d"
    last_err: Exception | None = None
    for host in ("query1", "query2"):
        try:
            resp = _session().get(
                f"https://{host}.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(ins.symbol)}",
                params={"range": rng, "interval": interval, "includePrePost": "false"},
                timeout=30,
            )
            resp.raise_for_status()
            payload = resp.json()["chart"]
            if payload.get("error"):
                raise RuntimeError(payload["error"])
            result = payload["result"][0]
            ts = result["timestamp"]
            q = result["indicators"]["quote"][0]
            df = pd.DataFrame({
                "open": q["open"], "high": q["high"], "low": q["low"],
                "close": q["close"], "volume": q.get("volume", [None] * len(ts)),
            }, index=pd.to_datetime(ts, unit="s", utc=True))
            for col in OHLCV:
                df[col] = pd.to_numeric(df[col], errors="coerce")
            return df.dropna(subset=["open", "high", "low", "close"]).sort_index()
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"yahoo fetch failed for {ins.symbol}: {last_err}")


# --------------------------------------------------------------------------- public API
def resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    out = df.resample(PANDAS_FREQ.get(rule, rule), label="left", closed="left").agg({
        "open": "first", "high": "max", "low": "min",
        "close": "last", "volume": "sum",
    })
    return out.dropna(subset=["open", "high", "low", "close"])


def drop_incomplete(df: pd.DataFrame, interval: str) -> pd.DataFrame:
    """Remove the currently-forming candle so no signal ever peeks at a live bar."""
    if df.empty:
        return df
    step = tf_delta(interval)
    now = pd.Timestamp(datetime.now(timezone.utc))
    if now - df.index[-1] < step:
        return df.iloc[:-1]
    return df


def fetch_deriv(ins: Instrument, interval: str, days: int) -> pd.DataFrame:
    """Deriv public market data over WebSocket.

    Uses app_id 1089 (Deriv's public demo id) and ticks_history, so no account or
    token is needed. Deriv caps a single response at 5000 candles; we page backwards
    with `end` until the requested window is covered.
    """
    import asyncio
    import json

    import websockets

    granularity = INTERVAL_MS[interval] // 1000
    want = int(days * 86400 / granularity)
    uri = "wss://ws.derivws.com/websockets/v3?app_id=1089"

    async def _fetch() -> list[dict]:
        candles: list[dict] = []
        end = "latest"
        async with websockets.connect(uri, open_timeout=25) as ws:
            while len(candles) < want:
                req = {"ticks_history": ins.symbol, "adjust_start_time": 1,
                       "count": min(5000, want - len(candles)), "end": end,
                       "granularity": granularity, "style": "candles"}
                await ws.send(json.dumps(req))
                msg = json.loads(await ws.recv())
                if "error" in msg:
                    raise RuntimeError(msg["error"].get("message", "deriv error"))
                batch = msg.get("candles") or []
                if not batch:
                    break
                candles = batch + candles
                end = str(batch[0]["epoch"] - 1)
                if len(batch) < 5000:
                    break
        return candles

    try:
        raw = asyncio.run(_fetch())
    except Exception as exc:
        msg = str(exc)
        if "530" in msg or "handshake" in msg.lower():
            raise RuntimeError(
                "Deriv feed unreachable from this host (Cloudflare 530 on "
                "ws.derivws.com). It works from a normal network - run the bot "
                "where outbound WebSockets to Deriv are allowed.") from None
        raise
    if not raw:
        raise RuntimeError(f"deriv returned no candles for {ins.symbol}")
    df = pd.DataFrame(raw)
    df["ts"] = pd.to_datetime(df["epoch"], unit="s", utc=True)
    for col in ("open", "high", "low", "close"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["volume"] = 0.0
    return df.set_index("ts")[OHLCV].sort_index()


def fetch_mt5(ins: Instrument, interval: str, days: int) -> pd.DataFrame:
    """MT5 bars are pushed in by mt5_bridge.py on the user's Windows machine.

    The terminal package is Windows-only and needs broker credentials, so this
    process never talks to MT5 directly. It reads whatever the bridge last sent.
    """
    path = MT5_CACHE / f"{ins.cache_key}_{interval}.csv"
    if not path.exists():
        raise RuntimeError(
            f"no MT5 data for {ins.name} {interval}. Run mt5_bridge.py on the Windows "
            f"machine that has MetaTrader 5 open, pointing it at this server.")
    age_h = (time.time() - path.stat().st_mtime) / 3600
    if age_h > 6:
        raise RuntimeError(
            f"MT5 data for {ins.name} {interval} is {age_h:.1f}h old. "
            f"Check that mt5_bridge.py is still running.")
    df = pd.read_csv(path, index_col=0, parse_dates=True)
    df.index = pd.to_datetime(df.index, utc=True)
    return df.sort_index()


def _provider(ins: Instrument):
    return {"binance": fetch_binance, "bybit": fetch_bybit, "yahoo": fetch_yahoo,
            "deriv": fetch_deriv, "mt5": fetch_mt5}.get(ins.provider, fetch_yahoo)


def load_candles(ins: Instrument, interval: str, days: int,
                 refresh_hours: float = 1.0, cache_dir: Path = CACHE) -> pd.DataFrame:
    """Fetch with an on-disk cache. Cache is a CSV keyed by instrument+interval."""
    path = cache_dir / f"{ins.cache_key}_{interval}.csv"
    fresh = path.exists() and (time.time() - path.stat().st_mtime) < refresh_hours * 3600
    if fresh:
        df = pd.read_csv(path, index_col=0, parse_dates=True)
        df.index = pd.to_datetime(df.index, utc=True)
    else:
        df = _provider(ins)(ins, interval, days)
        df.to_csv(path)
    return drop_incomplete(df, interval)


def load_context(cfg, interval: str, days: int) -> pd.DataFrame | None:
    """VIX-style risk regime. Returns close series or None if unavailable."""
    if not cfg.context:
        return None
    try:
        df = load_candles(cfg.context[0], interval, days)
        return df["close"] if not df.empty else None
    except Exception:
        return None


def validate(df: pd.DataFrame, ins: Instrument, interval: str) -> dict:
    """Sanity report so a broken feed never silently produces signals."""
    step = pd.Timedelta(milliseconds=INTERVAL_MS[interval])
    gaps = df.index.to_series().diff().dropna()
    bad = int((gaps > step * 3).sum())
    zero = int((df["close"] <= 0).sum())
    return {
        "symbol": ins.name, "interval": interval, "bars": len(df),
        "first": str(df.index[0]), "last": str(df.index[-1]),
        "gaps_gt_3bars": bad, "zero_or_negative_close": zero,
        "last_close": float(df["close"].iloc[-1]) if len(df) else None,
    }
