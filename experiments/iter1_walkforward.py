"""Walk-forward sanity check: is the trailing-stop 'edge' real, or just the 2024-26
gold bull? Slice all 7 years into N chronological windows and run each. A real edge
shows up in most windows; regime luck shows up only in the recent bull."""
import numpy as np
from src.data import load_candles
from src.backtest import prepare
from src.trend_ride import run_trail

df = prepare(load_candles("data/XAUUSD_H1.csv"), load_candles("data/XAUUSD_H1.csv"))
N = 6
bounds = np.linspace(0, len(df), N + 1, dtype=int)
print(f"H1 trailing-stop, {N} chronological windows:")
for i in range(N):
    part = df.iloc[bounds[i]:bounds[i + 1]]
    st = run_trail(part)
    pf = st.get("Profit Factor", float("nan"))
    print(f"  W{i+1} [{part.index[0].date()} .. {part.index[-1].date()}]: "
          f"Ret {st['Return [%]']:+6.2f}%  PF {pf:.2f}  "
          f"Win {st['Win Rate [%]']:4.1f}%  Trades {int(st['# Trades']):4d}")
