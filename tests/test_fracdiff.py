import numpy as np
import pandas as pd
from src.features.fracdiff import ffd_weights, frac_diff_ffd, min_ffd_d
from src.data import load_candles


def test_d1_equals_first_difference():
    # d=1 weights are exactly [1, -1] -> ordinary first difference
    w = ffd_weights(1.0)
    assert np.allclose(w, [1.0, -1.0])
    x = pd.Series(np.cumsum(np.ones(50)) + 100.0)
    fd = frac_diff_ffd(x, 1.0)
    assert np.allclose(fd.values, x.diff().dropna().values[-len(fd):])


def test_fractional_d_keeps_memory():
    # d=0.4 on a random walk stays highly correlated with the level (retains memory)
    rng = np.random.default_rng(0)
    x = pd.Series(np.cumsum(rng.normal(0, 1, 2000)) + 1000.0)
    fd = frac_diff_ffd(x, 0.4)
    corr = np.corrcoef(fd.values, x.loc[fd.index].values)[0, 1]
    assert corr > 0.8


def test_min_ffd_d_on_real_gold_is_fractional_and_stationary():
    close = load_candles("data/XAUUSD_H1.csv")["Close"]
    d, pval, corr = min_ffd_d(close, ds=np.round(np.arange(0.0, 1.01, 0.1), 2))
    assert 0.0 < d < 1.0            # a fractional d suffices (not full differencing)
    assert pval < 0.05             # stationary
    assert corr > 0.7              # still carries price memory
