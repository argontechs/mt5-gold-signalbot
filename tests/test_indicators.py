import numpy as np
import pandas as pd
from src.indicators import add_indicators


def _synth(n=300):
    idx = pd.date_range("2026-01-01", periods=n, freq="15min", tz="UTC")
    close = pd.Series(np.linspace(3900, 4000, n), index=idx)
    return pd.DataFrame({"Open": close, "High": close + 2,
                         "Low": close - 2, "Close": close,
                         "Volume": 100, "spread": 38}, index=idx)


def test_indicator_columns_present_and_finite():
    out = add_indicators(_synth())
    for col in ["ema_fast", "ema_slow", "atr", "rsi", "adx"]:
        assert col in out.columns
    tail = out.iloc[50:]  # after warmup
    assert tail[["ema_fast", "ema_slow", "atr", "rsi"]].notna().all().all()
    # On a steady uptrend, fast EMA sits above slow EMA and RSI is high.
    assert out["ema_fast"].iloc[-1] > out["ema_slow"].iloc[-1]
    assert out["rsi"].iloc[-1] > 60
