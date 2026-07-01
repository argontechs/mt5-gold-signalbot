"""Stationary, strictly-past-only feature matrix for the meta-model.

Every column is stationary by construction (fracdiff, returns, vol-normalized spreads,
cyclical calendar) — never a raw price or EMA level. The `test_no_lookahead` causality
test proves each feature at bar t uses only data <= t.
"""
import numpy as np
import pandas as pd
from ta.trend import EMAIndicator, ADXIndicator
from ta.momentum import RSIIndicator
from ta.volatility import AverageTrueRange
from src.features.fracdiff import frac_diff_ffd


def build_features(df, d=0.2, fd_thresh=1e-3):
    # fd_thresh caps the fracdiff memory window (~300 H1 bars at 1e-3); a smaller
    # threshold makes the window explode to thousands of bars for low d.
    c = df["Close"]
    logc = np.log(c)
    ret1 = logc.diff()
    atr = AverageTrueRange(df["High"], df["Low"], c, window=14).average_true_range()
    ema_f = EMAIndicator(c, 9).ema_indicator()
    ema_s = EMAIndicator(c, 21).ema_indicator()
    ema200 = c.ewm(span=200, adjust=False).mean()

    o = pd.DataFrame(index=df.index)
    o["fd_close"] = frac_diff_ffd(c, d, thresh=fd_thresh)     # stationary price-memory
    for h in (1, 4, 12, 24, 120):
        o[f"ret_{h}"] = logc.diff(h)                          # multi-horizon momentum
    for w in (12, 24, 120):
        o[f"vol_{w}"] = ret1.rolling(w).std()                # realized vol (gates/sizes)
    o["atr"] = atr
    o["ema_spread_atr"] = (ema_f - ema_s) / atr              # trend state, vol-normalized
    o["dist_ema200_atr"] = (c - ema200) / atr
    o["adx"] = ADXIndicator(df["High"], df["Low"], c, window=14).adx()
    o["rsi"] = RSIIndicator(c, 14).rsi()
    for L in (50, 100):
        o[f"mom_{L}"] = np.sign(logc.diff(L))                # vol-scaled momentum sign
    hr = df.index.hour.to_numpy()
    o["sin_h"] = np.sin(2 * np.pi * hr / 24)                 # cyclical session
    o["cos_h"] = np.cos(2 * np.pi * hr / 24)
    o["overlap"] = ((hr >= 12) & (hr < 16)).astype(int)      # London-NY overlap
    o["dow"] = df.index.dayofweek.to_numpy()
    return o.dropna()
