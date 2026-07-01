"""Honest baselines the ML must beat, net of the ~38pt spread, split by regime.

Vectorized sign-position backtests (no look-ahead: position acts on the NEXT bar).
Per the design these are the bar to beat; per the red-team, the pre-2024 (range) vs
2024-26 (bull) split is the binding first gate — 7yr of gold is really ~2 regimes."""
import numpy as np
import pandas as pd

BARS_PER_YEAR_H1 = 6000  # ~23h * ~5d * 52w


def stats(strat_ret, bars_per_year=BARS_PER_YEAR_H1):
    s = strat_ret.dropna()
    if len(s) == 0 or s.std() == 0:
        return {"sharpe": 0.0, "ret": 0.0, "n": len(s)}
    return {"sharpe": float(s.mean() / s.std() * np.sqrt(bars_per_year)),
            "ret": float(((1 + s).prod() - 1) * 100), "n": len(s)}


def _run(close, position, spread_usd=0.38):
    # position.shift(1): decide on bar t's close, earn bar t+1's return (no look-ahead).
    # cost charged on every unit of position change (spread crossed on entry/exit).
    r = close.pct_change()
    cost_frac = spread_usd / close
    turn = position.diff().abs().fillna(position.abs())
    return position.shift(1) * r - cost_frac * turn


def buy_hold(df):
    return _run(df["Close"], pd.Series(1.0, index=df.index))


def tsmom(df, lookback=60):
    return _run(df["Close"], np.sign(df["Close"] / df["Close"].shift(lookback) - 1.0))


def ma_cross(df, fast=50, slow=200):
    ef = df["Close"].ewm(span=fast, adjust=False).mean()
    es = df["Close"].ewm(span=slow, adjust=False).mean()
    return _run(df["Close"], np.sign(ef - es))
