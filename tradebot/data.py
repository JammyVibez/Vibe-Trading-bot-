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

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122 Safari/537.36"
BINANCE_HOSTS = ["https://data-api.binance.vision", "https://api.binance.com"]
OHLCV = ["open", "high", "low", "close", "volume"]
INTERVAL_MS = {"1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}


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
    out = df.resample(rule, label="left", closed="left").agg({
        "open": "first", "high": "max", "low": "min",
        "close": "last", "volume": "sum",
    })
    return out.dropna(subset=["open", "high", "low", "close"])


def drop_incomplete(df: pd.DataFrame, interval: str) -> pd.DataFrame:
    """Remove the currently-forming candle so no signal ever peeks at a live bar."""
    if df.empty:
        return df
    step = pd.Timedelta(milliseconds=INTERVAL_MS[interval])
    now = pd.Timestamp(datetime.now(timezone.utc))
    if now - df.index[-1] < step:
        return df.iloc[:-1]
    return df


def load_candles(ins: Instrument, interval: str, days: int,
                 refresh_hours: float = 1.0, cache_dir: Path = CACHE) -> pd.DataFrame:
    """Fetch with an on-disk cache. Cache is a CSV keyed by instrument+interval."""
    path = cache_dir / f"{ins.cache_key}_{interval}.csv"
    fresh = path.exists() and (time.time() - path.stat().st_mtime) < refresh_hours * 3600
    if fresh:
        df = pd.read_csv(path, index_col=0, parse_dates=True)
        df.index = pd.to_datetime(df.index, utc=True)
    else:
        df = (fetch_binance if ins.provider == "binance" else fetch_yahoo)(ins, interval, days)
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
