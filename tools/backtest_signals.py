"""Backtest the 'Quantum Signal Engine' signals vs real gold (Dukascopy M15), net of
the 38pt spread. Input: signals_compact.b64 (gzip+base64 of 'date,dir,entry' lines).
SL/TPs reconstructed (SL=entry∓10, TP1-5=entry±2..10). Scale-out: 0.2 unit/TP, 2-day cap."""
import base64
import gzip
import numpy as np
import pandas as pd
from src.data import load_candles

raw = "".join(open("signals_compact.b64").read().split())
raw += "=" * (-len(raw) % 4)
text = gzip.decompress(base64.b64decode(raw)).decode("utf-8")

sig = []
for line in text.splitlines():
    parts = line.split(",")
    if len(parts) != 3:
        continue
    date, d, entry = parts
    entry = float(entry)
    dirn = 1 if d == "BUY" else -1
    sl = entry - 10 * dirn
    tps = [entry + 2 * k * dirn for k in range(1, 6)]
    sig.append(dict(t=pd.Timestamp(date), d=dirn, entry=entry, sl=sl, tps=tps))
print(f"parsed signals: {len(sig)}")

px = load_candles("data/XAUUSD_M15.csv")
H, L, C, idx = px["High"].values, px["Low"].values, px["Close"].values, px.index
SPREAD = 0.38

res, wins_tp1 = [], 0
for s in sig:
    pos = idx.searchsorted(s["t"], side="right")
    if pos >= len(idx):
        continue
    end = min(pos + 192, len(idx))
    e, sl, tps, d = s["entry"], s["sl"], s["tps"], s["d"]
    closed, pnl, rem, hit_sl, tp1 = [False] * 5, 0.0, 5, False, False
    for j in range(pos, end):
        if (d == 1 and L[j] <= sl) or (d == -1 and H[j] >= sl):
            pnl += rem * 0.2 * d * (sl - e); rem = 0; hit_sl = True; break
        for k in range(5):
            if not closed[k] and ((d == 1 and H[j] >= tps[k]) or (d == -1 and L[j] <= tps[k])):
                closed[k] = True; rem -= 1; pnl += 0.2 * d * (tps[k] - e)
                if k == 0:
                    tp1 = True
        if rem == 0:
            break
    if rem > 0 and not hit_sl:
        pnl += rem * 0.2 * d * (C[min(end - 1, len(idx) - 1)] - e)
    wins_tp1 += tp1
    res.append(pnl - SPREAD)

r = np.array(res)
gross = r + SPREAD
print(f"\nbacktested: {len(r)} signals ({idx[0].date()}..{idx[-1].date()} price data)")
print(f"TP1 touched:            {wins_tp1 / len(r) * 100:.1f}%  (their likely 'win rate' claim)")
print(f"net-positive signals:   {(r > 0).mean() * 100:.1f}%")
print(f"GROSS (no cost):        ${gross.sum():+.2f} /0.01lot   avg ${gross.mean():+.3f}/sig")
print(f"NET (w/ 38pt spread):   ${r.sum():+.2f} /0.01lot   avg ${r.mean():+.3f}/sig")
print(f"NET at your 0.03 lot:   ${r.sum() * 3:+.2f}  over {len(r)} trades in ~5 weeks")
print(f"  on a $394 account:    {r.sum() * 3 / 394 * 100:+.1f}%")
