"""Indicator columns via the `ta` library (EMA / ATR / RSI / ADX)."""
import pandas as pd
from ta.trend import EMAIndicator, ADXIndicator
from ta.momentum import RSIIndicator
from ta.volatility import AverageTrueRange


def add_indicators(df, ema_fast=9, ema_slow=21, atr_n=14, rsi_n=14, adx_n=14):
    out = df.copy()
    out["ema_fast"] = EMAIndicator(out["Close"], window=ema_fast).ema_indicator()
    out["ema_slow"] = EMAIndicator(out["Close"], window=ema_slow).ema_indicator()
    out["atr"] = AverageTrueRange(out["High"], out["Low"], out["Close"], window=atr_n).average_true_range()
    out["rsi"] = RSIIndicator(out["Close"], window=rsi_n).rsi()
    out["adx"] = ADXIndicator(out["High"], out["Low"], out["Close"], window=adx_n).adx()
    return out
