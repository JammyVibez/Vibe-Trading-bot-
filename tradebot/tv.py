"""TradingView screener and quote client.

TradingView serves no public historical OHLC, so this module does the two things it
genuinely does well: find which pairs are actually moving, and provide an independent
technical read to cross-check our own indicators.

It also reaches exchanges that geo-block this host (Bybit, for one), which makes it a
useful price fallback rather than only a discovery tool.
"""
from __future__ import annotations

import requests

SCAN_URL = "https://scanner.tradingview.com/{market}/scan"
TIMEOUT = 25

# Recommend.All is TradingView's own aggregate technical rating on a -1..+1 scale,
# which is an independent second opinion on our setups rather than a copy of them.
COLUMNS = ["name", "close", "change", "Volatility.D", "volume",
           "Recommend.All", "RSI", "ADX", "ATR"]

# Without an exchange whitelist the screener returns wrapped tokens and dead pairs
# with absurd volatility numbers that would top any ranking.
EXCHANGES = {
    "crypto": ["BINANCE", "BYBIT", "OKX", "COINBASE"],
    "forex": ["FX_IDC", "OANDA", "FXCM", "SAXO"],
    "cfd": ["OANDA", "FXCM", "TVC", "CAPITALCOM"],
}

MIN_VOLUME = {"crypto": 50_000_000, "forex": 0, "cfd": 0}

# Metals and energy live in TradingView's CFD universe, not its forex one.
COMMODITY_MARKERS = ("XAU", "XAG", "GOLD", "SILVER", "OIL", "WTI", "BRENT")

# Same metal, different vendor ticker. Collapse so the ranking is not 3x gold.
COMMODITY_ALIAS = {"GOLD": "XAUUSD", "SILVER": "XAGUSD", "WTI": "USOIL"}

# Bare XAU/XAG are ambiguous instruments quoted at a different scale entirely,
# so they are excluded rather than silently mixed in with spot gold.
AMBIGUOUS = {"XAU", "XAG", "OIL"}

MAJORS = {"USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF"}

# Quote currencies to strip when collapsing "the same coin on three venues".
# Ordered by liquidity so C98USDT wins over C98USDC and C98USD.
CRYPTO_QUOTES = ["USDT", "USDC", "FDUSD", "BUSD", "TUSD", "USD", "BTC", "ETH",
                 "EUR", "TRY", "BRL", "JPY", "GBP", "AUD"]

SYMBOL_MAP = {
    "BTC/USDT": ["BINANCE:BTCUSDT", "BYBIT:BTCUSDT", "OKX:BTCUSDT"],
    "ETH/USDT": ["BINANCE:ETHUSDT", "BYBIT:ETHUSDT", "OKX:ETHUSDT"],
    "SOL/USDT": ["BINANCE:SOLUSDT", "BYBIT:SOLUSDT", "OKX:SOLUSDT"],
    # OANDA first: FX_IDC reports volatility on a different scale, so mixing the two
    # makes cross-instrument comparisons meaningless.
    "XAU/USD": ["OANDA:XAUUSD", "TVC:GOLD", "FX_IDC:XAUUSD"],
    "EUR/USD": ["OANDA:EURUSD", "FX_IDC:EURUSD"],
    "GBP/USD": ["OANDA:GBPUSD", "FX_IDC:GBPUSD"],
    "USD/JPY": ["OANDA:USDJPY", "FX_IDC:USDJPY"],
    "AUD/USD": ["OANDA:AUDUSD", "FX_IDC:AUDUSD"],
    "USD/CAD": ["OANDA:USDCAD", "FX_IDC:USDCAD"],
    "GBP/JPY": ["OANDA:GBPJPY", "FX_IDC:GBPJPY"],
    "GBP/NZD": ["OANDA:GBPNZD", "FX_IDC:GBPNZD"],
    "EUR/AUD": ["OANDA:EURAUD", "FX_IDC:EURAUD"],
    "AUD/JPY": ["OANDA:AUDJPY", "FX_IDC:AUDJPY"],
}


def _market_for(tv_symbol: str) -> str:
    exchange, _, ticker = tv_symbol.partition(":")
    if exchange in EXCHANGES["crypto"]:
        return "crypto"
    if any(m in ticker.upper() for m in COMMODITY_MARKERS):
        return "cfd"
    return "forex"


def _post(market: str, body: dict) -> list[dict]:
    r = requests.post(SCAN_URL.format(market=market), json=body, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json().get("data", [])


def snapshots(tv_symbols: list[str]) -> dict[str, dict]:
    """Current values for exact TradingView symbols, grouped by market."""
    by_market: dict[str, list[str]] = {}
    for s in tv_symbols:
        by_market.setdefault(_market_for(s), []).append(s)

    out: dict[str, dict] = {}
    for market, symbols in by_market.items():
        try:
            rows = _post(market, {"symbols": {"tickers": symbols, "query": {"types": []}},
                                  "columns": COLUMNS})
        except Exception:
            continue
        for row in rows:
            v = dict(zip(COLUMNS, row["d"]))
            out[row["s"]] = {
                "tv_symbol": row["s"],
                "price": _num(v.get("close")),
                "change_pct": _num(v.get("change")),
                "volatility_d": _num(v.get("Volatility.D")),
                "volume": _num(v.get("volume")),
                "tv_rating": _num(v.get("Recommend.All")),
                "tv_rsi": _num(v.get("RSI")),
                "tv_adx": _num(v.get("ADX")),
                "tv_atr": _num(v.get("ATR")),
            }
    return out


def quote(name: str) -> dict | None:
    """Best available TradingView snapshot for one of our instruments."""
    candidates = SYMBOL_MAP.get(name, [])
    if not candidates:
        return None
    found = snapshots(candidates)
    for tv_symbol in candidates:
        if tv_symbol in found:
            return found[tv_symbol]
    return None


def volatility_pairs(market: str = "crypto", limit: int = 12) -> list[dict]:
    """Liquid pairs ranked by daily volatility, from TradingView's own data."""
    filters = [{"left": "exchange", "operation": "in_range",
                "right": EXCHANGES.get(market, EXCHANGES["crypto"])}]
    min_vol = MIN_VOLUME.get(market, 0)
    if min_vol:
        filters.append({"left": "volume", "operation": "greater", "right": min_vol})

    # forex and cfd are dominated by illiquid exotics at the top of a volatility
    # ranking, so pull a wide window and let the client-side filters below do the work
    width = limit * 4 if market == "crypto" else 600
    rows = _post(market, {"filter": filters, "columns": COLUMNS,
                          "sort": {"sortBy": "Volatility.D", "sortOrder": "desc"},
                          "range": [0, width]})

    best: dict[str, dict] = {}
    for row in rows:
        v = dict(zip(COLUMNS, row["d"]))
        # TradingView lists the same pair several ways (AUDCHF, AUDCHF.ONE,
        # AUDCHF.PRO.OTMS). Collapse them to one ticker or the ranking is all duplicates.
        ticker = v["name"]
        perp = ticker.endswith(".P")
        clean = ticker[:-2] if perp else ticker.split(".")[0]

        if market == "forex":
            base, quote_ccy = clean[:3], clean[3:6]
            if base not in MAJORS or quote_ccy not in MAJORS:
                continue
            if base == quote_ccy:
                continue
        if market == "cfd":
            if clean.upper() in AMBIGUOUS:
                continue
            if not any(m in clean.upper() for m in COMMODITY_MARKERS):
                continue
            clean = COMMODITY_ALIAS.get(clean.upper(), clean)

        # Collapse BTCUSDT / BTCUSDC / BTCUSD to one row, or the list is all duplicates.
        # The key is the base asset; the ticker stays the full tradable symbol.
        key = clean
        if market == "crypto":
            for q in CRYPTO_QUOTES:
                if clean.endswith(q) and len(clean) > len(q):
                    key = clean[: -len(q)]
                    break

        # Prefer the plain symbol over a suffixed variant, then the deeper market.
        plain = "." not in ticker
        prev = best.get(key)
        if prev:
            if prev["_plain"] and not plain:
                continue
            if prev["_plain"] == plain and (prev["volume"] or 0) >= (_num(v.get("volume")) or 0):
                continue
        best[key] = {
            "tv_symbol": row["s"],
            "exchange": row["s"].split(":")[0],
            "ticker": clean,
            "perp": perp,
            "price": _num(v.get("close")),
            "change_pct": _num(v.get("change")),
            "volatility_d": _num(v.get("Volatility.D")),
            "volume": _num(v.get("volume")),
            "tv_rating": _round(v.get("Recommend.All"), 3),
            "tv_rsi": _round(v.get("RSI"), 1),
            "tv_adx": _round(v.get("ADX"), 1),
            "tv_atr": _round(v.get("ATR"), 6),
            "_plain": plain,
        }
    rows = sorted(best.values(), key=lambda x: x["volatility_d"] or 0, reverse=True)[:limit]
    for r in rows:
        r.pop("_plain", None)
    return rows


def chart_url(name: str) -> str:
    """Interactive TradingView chart, for when a static PNG is not enough."""
    symbols = SYMBOL_MAP.get(name)
    if symbols:
        return f"https://www.tradingview.com/chart/?symbol={symbols[0]}"
    return f"https://www.tradingview.com/chart/?symbol={name.replace('/', '')}"


def _num(v):
    try:
        f = float(v)
        return None if f != f else f  # drop NaN
    except (TypeError, ValueError):
        return None


def _round(v, places: int):
    f = _num(v)
    return None if f is None else round(f, places)
