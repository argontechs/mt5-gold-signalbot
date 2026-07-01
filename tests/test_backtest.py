import numpy as np
import pandas as pd
from src.backtest import prepare, run_backtest


def _synth(n, freq):
    idx = pd.date_range("2026-01-01", periods=n, freq=freq, tz="UTC")
    rng = np.random.default_rng(0)
    steps = rng.normal(0, 1, n).cumsum()
    close = pd.Series(3950 + steps, index=idx)
    return pd.DataFrame({"Open": close.shift(1).fillna(close.iloc[0]),
                         "High": close + 1.5, "Low": close - 1.5,
                         "Close": close, "Volume": 100, "spread": 38}, index=idx)


def test_backtest_runs_and_reports():
    df = prepare(_synth(2000, "15min"), _synth(500, "1h"))
    stats = run_backtest(df)
    assert "Return [%]" in stats.index
    assert stats["# Trades"] >= 0
