"""Measure ATR at 5m/15m vs realistic round-trip cost, per instrument.

This is the make-or-break number for scalping: if round-trip cost is a large
fraction of 1R, no entry logic can save the system.
"""
import warnings
warnings.filterwarnings("ignore")

import numpy as np
import pandas as pd

from tradebot.config import load_config
from tradebot.data import load_candles
from tradebot.indicators import atr

cfg = load_config()

ROWS = []
for ins in cfg.instruments:
    for tf in ("5m", "15m", "4h"):
        try:
            df = load_candles(ins, tf, 60 if tf != "4h" else 730, refresh_hours=24)
        except Exception as e:
            ROWS.append((ins.name, tf, None, None, str(e)[:40]))
            continue
        if len(df) < 200:
            ROWS.append((ins.name, tf, len(df), None, "too few bars"))
            continue
        a = atr(df, 14)
        atr_bps = float((a / df["close"]).median() * 1e4)
        cost_bps = cfg.cost_bps(ins.group) * 2
        # stop assumed 1.5 ATR beyond structure, so 1R ~= 1.5 * ATR
        r_bps = 1.5 * atr_bps
        ROWS.append((ins.name, tf, len(df), round(atr_bps, 1), round(cost_bps / r_bps * 100, 1)))

bad = [r for r in ROWS if len(r) < 5 or r[3] is None]
if bad:
    print("skipped:", bad[:8])
out = pd.DataFrame([r for r in ROWS if len(r) == 5 and r[3] is not None],
                   columns=["instrument", "tf", "bars", "atr_bps", "cost_pct_of_1R"])
print(out.to_string(index=False))
print("\ncost as % of 1R - above ~20% the setup needs an unrealistic win rate to survive")
