"""Dedicated M1/M5 scalping strategy — tight RSI(2) mean-reversion snap-back with
1xATR stop and 1xATR target. This is a genuine scalp design (not the trend strategy
on fast bars), so the M1/M5 comparison is a fair test of the scalping thesis."""
import numpy as np
import pandas as pd
from backtesting import Backtest, Strategy
from ta.momentum import RSIIndicator
from ta.volatility import AverageTrueRange


def scalp_score(row, session_hours=range(7, 17)):
    if row["hour"] not in session_hours:
        return 0
    if row["rsi2"] <= 5:
        return 1   # oversold snap-back long
    if row["rsi2"] >= 95:
        return -1  # overbought snap-back short
    return 0


def add_scalp_indicators(df, atr_n=14):
    out = df.copy()
    out["rsi2"] = RSIIndicator(out["Close"], window=2).rsi()
    out["atr"] = AverageTrueRange(out["High"], out["Low"], out["Close"], window=atr_n).average_true_range()
    out["hour"] = out.index.hour.astype(int)
    return out.dropna()


class Scalper(Strategy):
    size_frac = 0.9

    def init(self):
        pass

    def next(self):
        if self.position:
            return
        atr = self.data.atr[-1]
        if atr <= 0:
            return
        s = scalp_score({"rsi2": self.data.rsi2[-1], "hour": int(self.data.hour[-1])})
        price = self.data.Close[-1]
        if s == 1:
            self.buy(size=self.size_frac, sl=price - atr, tp=price + atr)
        elif s == -1:
            self.sell(size=self.size_frac, sl=price + atr, tp=price - atr)


def run_scalp_backtest(df, spread_usd=0.38, comm_slip_frac=0.00002,
                       size_frac=0.9, cash=5000, margin=0.02):
    approx_price = float(df["Close"].median())
    Scalper.size_frac = size_frac
    bt = Backtest(df, Scalper, cash=cash, spread=spread_usd / approx_price,
                  commission=comm_slip_frac, margin=margin, trade_on_close=False,
                  exclusive_orders=True, finalize_trades=True)
    return bt.run()
