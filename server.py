"""FastAPI backend for the dashboard.

Serves the JSON the frontend needs plus the rendered chart PNGs. Everything
expensive is cached in-process and refreshed by a background thread, so the UI
never waits on a 30-second scan.

    python3 server.py            # http://0.0.0.0:12000
"""
from __future__ import annotations

import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from tradebot import backtest, chart, explain, scan as scanner
from tradebot import sources, tv
from tradebot.config import ROOT, load_config
from tradebot.data import MT5_CACHE
from tradebot.pipeline import prepare

OUT = ROOT / "out"
WEB = ROOT / "web"
OUT.mkdir(exist_ok=True)
(OUT / "charts").mkdir(exist_ok=True)

app = FastAPI(title="Signal Desk", version="2.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                   allow_headers=["*"])

SCAN_TTL = 90          # seconds before a scan is considered stale
_BT_LOCK = threading.Lock()
_SCANS: dict[str, dict[str, Any]] = {}
_BT: dict[str, dict[str, Any]] = {}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


# --------------------------------------------------------------------- scan cache
def _row_json(row) -> dict[str, Any]:
    d: dict[str, Any] = {
        "symbol": row.instrument.symbol,
        "name": row.instrument.name,
        "group": row.instrument.group,
        "provider": row.instrument.provider,
        "digits": row.instrument.digits,
        "regime": row.regime,
        "adx": round(row.adx, 1),
        "atr_pct": round(row.atr_pct, 1),
        "close": row.close,
        "note": row.note,
        "error": row.error,
        "bars_ago": row.bars_ago,
        "signal": None,
    }
    s = row.signal
    if s is not None and s.levels is not None:
        d["signal"] = {
            "side": s.side,
            "setup": s.setup,
            "confidence": s.confidence,
            "time": s.time.strftime("%Y-%m-%d %H:%M UTC"),
            "entry": s.entry_ref,
            "sl": s.sl,
            "tp1": s.levels.tp1,
            "tp2": s.levels.tp2,
            "rr_tp2": round(s.levels.rr_tp2, 2),
            "risk_per_unit": s.levels.risk_per_unit,
            "cost_pct_of_r": round(s.cost_pct_of_r, 1),
            "reasons": s.reasons,
            "features": {k: (round(v, 6) if isinstance(v, float) else v)
                         for k, v in s.features.items()},
        }
    return d


def _build_scan(profile: str, lookback: int = 1) -> dict[str, Any]:
    cfg = load_config("config.yaml", profile)
    rows = scanner.scan(cfg, lookback=lookback, charts=False)
    payload = {
        "profile": profile,
        "entry_tf": cfg.timeframes["entry"],
        "trend_tf": cfg.timeframes["trend"],
        "setups": cfg.strategy["setups"],
        "generated_at": _now(),
        "rows": [_row_json(r) for r in rows],
    }
    payload["counts"] = {
        "instruments": len(rows),
        "signals": sum(1 for r in rows if r.signal is not None),
        "long": sum(1 for r in rows if r.signal and r.signal.side == "long"),
        "short": sum(1 for r in rows if r.signal and r.signal.side == "short"),
        "errors": sum(1 for r in rows if r.error),
    }
    return payload


def get_scan(profile: str, lookback: int = 1, force: bool = False) -> dict[str, Any]:
    key = f"{profile}:{lookback}"
    cached = _SCANS.get(key)
    if cached and not force and time.time() - cached["_ts"] < SCAN_TTL:
        return cached["data"]
    data = _build_scan(profile, lookback)
    _SCANS[key] = {"data": data, "_ts": time.time()}
    return data


# ----------------------------------------------------------------- backtest cache
def _build_backtest(profile: str) -> dict[str, Any]:
    cfg = load_config("config.yaml", profile)
    p = dict(cfg.strategy)
    trades, per_ins, errors = [], [], []
    for ins in cfg.instruments:
        try:
            df, _ = prepare(cfg, ins)
        except Exception as exc:
            errors.append({"instrument": ins.name, "error": str(exc)[:120]})
            continue
        if len(df) < 300:
            errors.append({"instrument": ins.name, "error": f"only {len(df)} bars"})
            continue
        res = backtest.run(df, p, cfg.cost_bps(ins.group), ins.name, profile=profile)
        trades += res.trades
        st = res.stats()
        per_ins.append({"instrument": ins.name, "group": ins.group, **st})

    pooled = backtest.BacktestResult(trades)
    st = pooled.stats()
    wf = pooled.walk_forward(0.7)

    curve, equity = [], 0.0
    for t in sorted(trades, key=lambda x: x.entry_time):
        equity += t.r_multiple
        curve.append({"t": t.entry_time.strftime("%Y-%m-%d"), "r": round(equity, 3)})

    eq = cfg.account["equity"]
    risk_pct = cfg.account["risk_per_trade_pct"]
    return {
        "profile": profile,
        "entry_tf": cfg.timeframes["entry"],
        "trend_tf": cfg.timeframes["trend"],
        "stats": st,
        "walk_forward": wf,
        "by_setup": pooled.by("setup"),
        "by_side": pooled.by("side"),
        "instruments": per_ins,
        "errors": errors,
        "equity_curve": curve[::max(1, len(curve) // 400)],
        "account": {
            "equity": eq,
            "risk_pct": risk_pct,
            "net_return_pct": round(st["total_r"] * risk_pct, 1),
            "max_dd_pct": round(st["max_dd_r"] * risk_pct, 1),
        },
        "generated_at": _now(),
    }


def _bt_worker(profile: str) -> None:
    with _BT_LOCK:
        _BT[profile] = {"status": "running", "started": time.time()}
    try:
        data = _build_backtest(profile)
        with _BT_LOCK:
            _BT[profile] = {"status": "ready", "data": data, "ts": time.time()}
    except Exception:
        with _BT_LOCK:
            _BT[profile] = {"status": "error", "error": traceback.format_exc()[-800:]}


def get_backtest(profile: str, wait: float = 0.0) -> dict[str, Any]:
    with _BT_LOCK:
        job = _BT.get(profile)
    if job is None:
        threading.Thread(target=_bt_worker, args=(profile,), daemon=True).start()
        return {"status": "running"}
    if job["status"] == "running":
        if wait:
            deadline = time.time() + wait
            while time.time() < deadline:
                time.sleep(0.5)
                with _BT_LOCK:
                    job = _BT.get(profile, job)
                if job["status"] != "running":
                    break
        return {"status": job["status"]} if job["status"] == "running" else job
    return job


# ------------------------------------------------------------------------- routes
@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "time": _now()}


@app.get("/api/profiles")
def profiles() -> dict[str, Any]:
    cfg = load_config("config.yaml")
    out = []
    for name in cfg.profile_names():
        prof = cfg.profile(name)
        out.append({
            "name": name,
            "entry_tf": prof["timeframes"]["entry"],
            "trend_tf": prof["timeframes"]["trend"],
            "setups": prof["strategy"]["setups"],
            "min_confidence": prof["strategy"]["min_confidence"],
            "max_cost_pct_of_r": prof["strategy"]["max_cost_pct_of_r"],
        })
    return {"profiles": out, "default": cfg.active_profile}


@app.get("/api/scan")
def api_scan(profile: str = Query("swing"), lookback: int = 1,
             refresh: bool = False) -> dict[str, Any]:
    try:
        return get_scan(profile, lookback, refresh)
    except Exception as exc:
        raise HTTPException(500, f"{exc}")


@app.get("/api/backtest")
def api_backtest(profile: str = Query("swing"), wait: float = 25.0) -> JSONResponse:
    return JSONResponse(get_backtest(profile, wait))


@app.get("/api/screener")
def api_screener(market: str = Query("crypto"), limit: int = Query(12, ge=1, le=40)):
    """Liquid pairs ranked by daily volatility, straight from TradingView."""
    if market not in ("crypto", "forex", "cfd"):
        raise HTTPException(400, "market must be crypto, forex or cfd")
    try:
        pairs = tv.volatility_pairs(market, limit)
    except Exception as exc:
        raise HTTPException(502, f"TradingView screener unavailable: {exc}")
    return {
        "market": market,
        "count": len(pairs),
        "pairs": pairs,
        "note": ("Ranked by TradingView's own daily volatility. TradingView does not "
                 "publish historical OHLC, so charts for these still come from Binance, "
                 "Bybit, Yahoo or MT5."),
        "fetched_at": _now(),
    }


@app.get("/api/sources")
def api_sources(symbol: str = Query(...), profile: str = Query("swing")):
    """Compare the latest price from every feed that covers this instrument."""
    cfg = load_config("config.yaml", profile)
    try:
        ins = cfg.instrument(symbol)
    except KeyError:
        raise HTTPException(404, f"unknown instrument {symbol}")
    interval = cfg.profile()["timeframes"]["entry"]
    try:
        return sources.compare(cfg, ins, interval)
    except Exception as exc:
        raise HTTPException(502, f"source comparison failed: {exc}")


@app.get("/api/chart")
def api_chart(symbol: str = Query(...), profile: str = Query("swing"),
              lookback: int = 40):
    cfg = load_config("config.yaml", profile)
    try:
        ins = cfg.instrument(symbol)
    except KeyError:
        raise HTTPException(404, "unknown instrument")
    try:
        df, _ = prepare(cfg, ins)
        sig = scanner.latest(df, cfg.strategy, ins.name, lookback=max(lookback, 40),
                             cost_bps=cfg.cost_bps(ins.group), profile=profile)
        if sig is None:
            raise HTTPException(404, "signal no longer present")
        path = OUT / "charts" / f"{ins.cache_key}_{sig.side}_{sig.setup}_{profile}.png"
        chart.render(sig, df, ins, path, digits=ins.digits)
        return FileResponse(path, media_type="image/png",
                            headers={"Cache-Control": "no-store"})
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500, str(exc)[:200])


@app.get("/api/explain")
def api_explain(symbol: str = Query(...), profile: str = Query("swing")):
    cfg = load_config("config.yaml", profile)
    try:
        ins = cfg.instrument(symbol)
        df, _ = prepare(cfg, ins)
    except Exception as exc:
        raise HTTPException(400, str(exc)[:200])
    sig = scanner.latest(df, cfg.strategy, ins.name, lookback=40,
                         cost_bps=cfg.cost_bps(ins.group), profile=profile)
    if sig is None:
        raise HTTPException(404, "no active signal")
    return {"text": explain.format_signal(sig, ins, cfg)}


@app.get("/api/costs")
def api_costs(profile: str = Query("scalp")) -> dict[str, Any]:
    """Cost gate table: what each instrument costs as a share of its own 1R."""
    from tradebot.indicators import atr
    cfg = load_config("config.yaml", profile)
    rows = []
    for ins in cfg.instruments:
        try:
            df, _ = prepare(cfg, ins)
            if len(df) < 250:
                continue
            a = atr(df, cfg.strategy["atr_period"])
            atr_bps = float((a / df["close"]).median() * 1e4)
        except Exception as exc:
            rows.append({"instrument": ins.name, "group": ins.group,
                         "error": str(exc)[:80]})
            continue
        cost_bps = cfg.cost_bps(ins.group) * 2
        r_bps = cfg.strategy["stop_buffer_atr"] * atr_bps
        pct = 100 * cost_bps / r_bps if r_bps > 0 else 999
        rows.append({
            "instrument": ins.name, "group": ins.group,
            "atr_bps": round(atr_bps, 1), "cost_bps": round(cost_bps, 1),
            "cost_pct_of_r": round(pct, 1),
            "passes_gate": pct <= cfg.strategy["max_cost_pct_of_r"],
        })
    return {"profile": profile, "max_cost_pct_of_r": cfg.strategy["max_cost_pct_of_r"],
            "rows": rows}


@app.post("/api/ingest")
async def api_ingest(payload: dict):
    """Bars pushed in by mt5_bridge.py. Writes the same CSV the engine caches."""
    import os

    token = os.environ.get("INGEST_TOKEN")
    if token and payload.get("token") != token:
        raise HTTPException(401, "bad ingest token")

    cfg = load_config("config.yaml")
    try:
        ins = cfg.instrument(payload.get("symbol", ""))
    except KeyError:
        raise HTTPException(404, "unknown instrument")
    interval = payload.get("interval")
    bars = payload.get("bars") or []
    if not bars:
        raise HTTPException(400, "no bars")
    if interval not in ("5m", "15m", "30m", "1h", "4h", "1d"):
        raise HTTPException(400, f"unsupported interval {interval}")

    df = pd.DataFrame(bars)
    need = {"time", "open", "high", "low", "close"}
    if not need.issubset(df.columns):
        raise HTTPException(400, f"bars need columns {sorted(need)}")
    df["time"] = pd.to_datetime(df["time"], utc=True)
    df = df.set_index("time").sort_index()
    if "volume" not in df.columns:
        df["volume"] = 0.0
    df = df[["open", "high", "low", "close", "volume"]].astype(float)

    MT5_CACHE.mkdir(parents=True, exist_ok=True)
    df.to_csv(MT5_CACHE / f"{ins.cache_key}_{interval}.csv")
    _SCANS.clear()
    return {"ok": True, "symbol": ins.name, "interval": interval,
            "bars": len(df), "last": str(df.index[-1])}


@app.get("/")
def index():
    f = WEB / "index.html"
    if not f.exists():
        return JSONResponse({"error": "frontend not built"}, status_code=500)
    return FileResponse(f)


app.mount("/static", StaticFiles(directory=str(WEB)), name="static")


if __name__ == "__main__":
    import os

    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "12000")),
                log_level=os.environ.get("LOG_LEVEL", "info"))
