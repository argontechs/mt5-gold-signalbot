"""Does an LLM predict gold? Fresh `claude -p` instances predict the next 24 H1 bars from
BLIND historical snapshots (prices shown relative to entry, so no hindsight from knowing
gold's real 2026 path). Scored vs reality net of the 38pt spread. This is the honest,
fast 'demo' before we build any live bot around an LLM predictor.
"""
import json
import re
import subprocess
import numpy as np
from concurrent.futures import ThreadPoolExecutor, as_completed
from src.data import load_candles
from src.indicators import add_indicators

SPREAD = 0.38
N_SAMPLES = 36
LOOKBACK, LOOKAHEAD = 24, 48  # H1 bars shown / bars to resolve the trade

KB = ("Forex knowledge you may use: trend-following (EMA 9/21/50 alignment, ADX>25=trend), "
      "breakouts of recent highs/lows, RSI mean-reversion (>70 overbought/<30 oversold), "
      "momentum, support/resistance, session effects. Gold trends but is noisy on H1.")


def build_snapshot(df, i):
    e = df["Close"].iloc[i]
    closes = df["Close"].iloc[i - LOOKBACK:i + 1].values - e
    row = df.iloc[i]
    lines = [f"XAUUSD H1 snapshot (all prices are OFFSETS from current price=0.0):",
             "last 25 hourly closes: " + ", ".join(f"{c:+.1f}" for c in closes),
             f"EMA9 {row.ema_fast - e:+.1f}, EMA21 {row.ema_slow - e:+.1f}, "
             f"RSI {row.rsi:.0f}, ATR {row.atr:.1f}, ADX {row.adx:.0f}",
             f"recent 24h high {df['High'].iloc[i-24:i+1].max()-e:+.1f}, "
             f"low {df['Low'].iloc[i-24:i+1].min()-e:+.1f}"]
    return "\n".join(lines)


def predict(snapshot):
    prompt = (f"You are an expert forex trader. {KB}\n\n{snapshot}\n\n"
              "Predict the next ~24 hours. Reply with ONLY one JSON object, no other text: "
              '{"dir":"BUY" or "SELL", "conf":0-100, "sl_usd":number, "tp_usd":number}')
    try:
        out = subprocess.run(["claude", "-p", prompt], capture_output=True,
                             text=True, timeout=180).stdout
    except Exception:
        return None
    m = re.search(r'\{[^{}]*"dir"[^{}]*\}', out)
    if not m:
        return None
    try:
        j = json.loads(m.group(0))
        return dict(dir=j["dir"].upper(), conf=float(j.get("conf", 50)),
                   sl=abs(float(j["sl_usd"])), tp=abs(float(j["tp_usd"])))
    except Exception:
        return None


def score(df, i, p):
    e = df["Close"].iloc[i]
    d = 1 if p["dir"] == "BUY" else -1
    tp, sl = e + d * p["tp"], e - d * p["sl"]
    H = df["High"].iloc[i + 1:i + 1 + LOOKAHEAD].values
    L = df["Low"].iloc[i + 1:i + 1 + LOOKAHEAD].values
    for j in range(len(H)):
        if (d == 1 and L[j] <= sl) or (d == -1 and H[j] >= sl):
            pnl = d * (sl - e); break
        if (d == 1 and H[j] >= tp) or (d == -1 and L[j] <= tp):
            pnl = d * (tp - e); break
    else:
        pnl = d * (df["Close"].iloc[i + LOOKAHEAD] - e)
    fut_dir = np.sign(df["Close"].iloc[i + 24] - e)
    return pnl - SPREAD, (fut_dir == d)  # net pnl (0.01 lot), direction-correct?


def main():
    df = add_indicators(load_candles("data/XAUUSD_H1.csv")).dropna().reset_index(drop=True)
    lo, hi = len(df) - 10000, len(df) - LOOKAHEAD - 1
    idxs = np.linspace(lo, hi, N_SAMPLES, dtype=int)
    print(f"predicting {len(idxs)} blind gold snapshots with fresh Claude instances...")

    def job(i):
        return i, predict(build_snapshot(df, i))

    preds = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(job, int(i)) for i in idxs]
        for k, f in enumerate(as_completed(futs), 1):
            i, p = f.result()
            preds[i] = p
            print(f"  {k}/{len(idxs)} done", flush=True)

    pnls, correct, confs = [], [], []
    for i in idxs:
        p = preds.get(int(i))
        if not p:
            continue
        pnl, ok = score(df, int(i), p)
        pnls.append(pnl); correct.append(ok); confs.append(p["conf"])
    pnls = np.array(pnls)
    print(f"\n=== LLM GOLD PREDICTION TEST ({len(pnls)} valid predictions) ===")
    print(f"direction correct (24h):  {np.mean(correct)*100:.1f}%   (coin flip = 50%)")
    print(f"trade win rate (TP<SL):    {(pnls>0).mean()*100:.1f}%")
    print(f"avg confidence claimed:    {np.mean(confs):.0f}%")
    print(f"NET P&L per 0.01 lot:      ${pnls.sum():+.2f}  (avg ${pnls.mean():+.3f}/trade)")
    print(f"NET at 0.03 lot:           ${pnls.sum()*3:+.2f} over {len(pnls)} trades")


if __name__ == "__main__":
    main()
