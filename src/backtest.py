"""Backtest harness: prepare data + confluence strategy + realistic cost model.

Cost model uses backtesting.py's native `spread` (bid-ask, relative to price) plus
`commission` (per side, applied at entry AND exit) to cover broker fee + slippage.
This is the crux of the M1/M5 question: more trades pay the spread more often."""
import numpy as np
import pandas as pd
from backtesting import Backtest, Strategy
from src.indicators import add_indicators


def prepare(entry_df, h1_df, breakout_lookback=20):
    df = add_indicators(entry_df)
    # H1 trend = sign of EMA50 slope over 3 bars (soft directional bias).
    h1_ema50 = h1_df["Close"].ewm(span=50, adjust=False).mean()
    h1_trend = np.sign(h1_ema50 - h1_ema50.shift(3)).fillna(0)
    df["h1_trend"] = h1_trend.reindex(df.index, method="ffill").fillna(0).astype(int)
    hi = df["High"].rolling(breakout_lookback).max().shift(1)
    lo = df["Low"].rolling(breakout_lookback).min().shift(1)
    df["broke_high"] = (df["Close"] > hi).astype(int)
    df["broke_low"] = (df["Close"] < lo).astype(int)
    df["hour"] = df.index.hour.astype(int)
    return df.dropna()


class Confluence(Strategy):
    atr_mult = 2.0
    rr = 2.0
    size_units = 10  # fixed units, no compounding/leverage — clean per-trade edge signal

    def init(self):
        pass

    def next(self):
        if self.position:
            return
        atr = self.data.atr[-1]
        if atr <= 0:
            return
        from src.signal import score
        row = dict(ema_fast=self.data.ema_fast[-1], ema_slow=self.data.ema_slow[-1],
                   rsi=self.data.rsi[-1], adx=self.data.adx[-1],
                   h1_trend=int(self.data.h1_trend[-1]), hour=int(self.data.hour[-1]),
                   broke_high=bool(self.data.broke_high[-1]),
                   broke_low=bool(self.data.broke_low[-1]))
        s = score(row)
        price = self.data.Close[-1]
        stop_dist = self.atr_mult * atr
        if s >= 2:
            self.buy(size=self.size_units, sl=price - stop_dist, tp=price + self.rr * stop_dist)
        elif s <= -2:
            self.sell(size=self.size_units, sl=price + stop_dist, tp=price - self.rr * stop_dist)


def _cost_params(df, spread_usd, comm_slip_frac):
    approx_price = float(df["Close"].median())
    return spread_usd / approx_price, comm_slip_frac


def run_backtest(df, spread_usd=0.38, comm_slip_frac=0.00002,
                 atr_mult=2.0, rr=2.0, size_units=10, cash=1_000_000):
    spread_frac, comm = _cost_params(df, spread_usd, comm_slip_frac)
    Confluence.atr_mult = atr_mult
    Confluence.rr = rr
    Confluence.size_units = size_units
    # margin=1.0 (no leverage), large cash + tiny fixed size => no margin blowups,
    # equal-weighted trades => Return%/PF reflect real per-trade edge after costs.
    bt = Backtest(df, Confluence, cash=cash, spread=spread_frac, commission=comm,
                  margin=1.0, trade_on_close=False, exclusive_orders=True,
                  finalize_trades=True)
    return bt.run()
