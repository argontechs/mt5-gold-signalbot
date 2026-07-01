"""Iteration 2: add a 200-EMA trend-regime direction filter to the trailing strategy.
Walk-forward across 6 windows — does filtering out counter-trend/chop trades sharpen
the edge and cut the losing rangebound years, or does it just reduce sample size?"""
import numpy as np
from src.data import load_candles
from src.backtest import prepare
from src.trend_ride import add_ema200, run_trail

df = add_ema200(prepare(load_candles("data/XAUUSD_H1.csv"),
                        load_candles("data/XAUUSD_H1.csv")))
N = 6
bounds = np.linspace(0, len(df), N + 1, dtype=int)
for tag, regime in [("NO regime filter (iter1)", False), ("200-EMA regime filter (iter2)", True)]:
    print(f"\n{tag}:")
    for i in range(N):
        part = df.iloc[bounds[i]:bounds[i + 1]]
        st = run_trail(part, use_regime=regime)
        pf = st.get("Profit Factor", float("nan"))
        print(f"  W{i+1} [{part.index[0].date()} .. {part.index[-1].date()}]: "
              f"Ret {st['Return [%]']:+6.2f}%  PF {pf:.2f}  "
              f"Win {st['Win Rate [%]']:4.1f}%  Trades {int(st['# Trades']):4d}")
