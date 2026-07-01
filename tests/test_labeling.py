import numpy as np
import pandas as pd
from src.labeling import cusum_events, triple_barrier


def _walk(n, drift, noise=2.0, start=2000.0, seed=0):
    """Random walk with drift — has real return-volatility for barrier sizing."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-01-01", periods=n, freq="h", tz="UTC")
    c = pd.Series(start + np.cumsum(drift + rng.normal(0, noise, n)), index=idx)
    return pd.DataFrame({"Open": c, "High": c + 2, "Low": c - 2, "Close": c}, index=idx)


def test_cusum_samples_on_moves():
    ev = cusum_events(_walk(500, 0.0)["Close"], threshold=0.01)
    assert 0 < len(ev) < 500


def test_long_wins_uptrend_loses_downtrend():
    up = _walk(600, drift=1.0, seed=1)
    lab = triple_barrier(up, cusum_events(up["Close"], 0.005),
                         pd.Series(1, index=up.index), pt=1.5, sl=1.0)
    assert lab["bin"].mean() > 0.6         # longs mostly win in an uptrend

    down = _walk(600, drift=-1.0, seed=2)
    lab2 = triple_barrier(down, cusum_events(down["Close"], 0.005),
                          pd.Series(1, index=down.index), pt=1.5, sl=1.0)
    assert lab2["bin"].mean() < 0.4        # longs mostly lose in a downtrend


def test_spread_makes_flat_a_loser():
    flat = _walk(800, drift=0.0, seed=3)
    lab = triple_barrier(flat, cusum_events(flat["Close"], 0.005),
                         pd.Series(1, index=flat.index), pt=1.0, sl=1.0, spread_usd=0.38)
    assert len(lab) > 0
    assert lab["ret"].mean() < 0           # symmetric bets net of spread lose in chop
