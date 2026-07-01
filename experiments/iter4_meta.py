"""THE RUN: meta-labeling model through the full gate, with the regime split as the
binding first test. Primary = vol-scaled momentum side; ML = P(win); costs = 38pt spread.
Reports whether the ML meta-layer beats its own primary and survives out-of-sample."""
import numpy as np
import pandas as pd
from src.data import load_candles
from src.features.build import build_features
from src.labeling import cusum_events, triple_barrier, ewm_vol
from src.model.meta import oof_meta_proba
from src.validation.stats import sharpe, deflated_sharpe, pbo, min_backtest_length

CUT = pd.Timestamp("2024-01-01", tz="UTC")

df = load_candles("data/XAUUSD_H1.csv")
feats = build_features(df)
side = np.sign(np.log(df["Close"]).diff(50)).reindex(df.index)  # primary: trend side

events = cusum_events(df["Close"], threshold=float(ewm_vol(df["Close"], 50).mean()))
events = events.intersection(feats.index)
events = pd.DatetimeIndex([e for e in events if side.loc[e] != 0])

lab = triple_barrier(df, events, side, pt=1.5, sl=1.0, vert_bars=24, spread_usd=0.38)
lab = lab[lab.index.isin(feats.index)]
X, y = feats.loc[lab.index], lab["bin"]
t1 = pd.Series(lab["t1"].values, index=lab.index)
entry = df["Close"].reindex(lab.index)
ret_frac = (lab["ret"] / entry)                       # per-trade return, net of spread

oof = oof_meta_proba(X, y, t1)
keep = oof.notna()
ret_frac, oof = ret_frac[keep], oof[keep]
print(f"Events: {len(lab)}  labelled  |  {keep.sum()} with OOF prediction  "
      f"|  base win-rate {y[keep].mean():.1%}")


def regime(series):
    s = series[series != 0]
    return (sharpe(s), sharpe(s[s.index < CUT]), sharpe(s[s.index >= CUT]), int((series != 0).sum()))


print(f"\n{'config':14s} {'Sharpe/trade':>12s} {'pre-2024':>9s} {'2024-26':>9s} {'trades':>7s}")
configs = {"Primary(all)": ret_frac}
for tp in (0.50, 0.55, 0.60):
    configs[f"Meta@{tp:.2f}"] = ret_frac.where(oof > tp, 0.0)
for name, s in configs.items():
    f, pre, bull, n = regime(s)
    print(f"{name:14s} {f:>12.3f} {pre:>9.3f} {bull:>9.3f} {n:>7d}")

# The gate: DSR (deflated for the configs tried) + PBO on the config matrix.
cols = {k: v for k, v in configs.items()}
M = pd.DataFrame(cols).fillna(0.0).to_numpy()
sr_trials = [sharpe(v[v != 0]) for v in cols.values()]
best = max(cols.items(), key=lambda kv: sharpe(kv[1][kv[1] != 0]))
dsr = deflated_sharpe(best[1][best[1] != 0].to_numpy(), sr_trials)
p_bo = pbo(M, n_blocks=8)
print(f"\nGATE  best={best[0]}  DSR={dsr:.3f} (need>0.95)  "
      f"PBO={p_bo:.3f} (need<0.05)  minBTL(4 trials,SR*0.4)={min_backtest_length(4,0.4):.1f}y vs 7.5y")
