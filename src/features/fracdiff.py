"""Fractional differentiation (López de Prado, AFML Ch.5).

The core fix for our bull-bias failure: raw price / EMA levels are non-stationary, and
tree models can't extrapolate beyond their training range — so a model trained on gold
at $1,300 can only 'work' as gold rises. Fractional differencing removes the unit root
(makes the series stationary → ADF passes) while KEEPING memory (unlike a full return,
d=1, which throws memory away). We use the minimum d that passes ADF.
"""
import numpy as np
import pandas as pd
from statsmodels.tsa.stattools import adfuller


def ffd_weights(d, thresh=1e-5):
    """Fixed-width fractional-diff weights [w0=1, w1, ...], truncated at |w|<thresh."""
    w = [1.0]
    k = 1
    while True:
        wk = -w[-1] * (d - k + 1) / k
        if abs(wk) < thresh:
            break
        w.append(wk)
        k += 1
    return np.array(w)


def frac_diff_ffd(series, d, thresh=1e-5):
    """Fixed-width-window fractional difference of a pandas Series."""
    w = ffd_weights(d, thresh)
    width = len(w) - 1
    vals = series.values.astype(float)
    wr = w[::-1]  # align w0 with the most recent obs
    out = np.full(len(vals), np.nan)
    for i in range(width, len(vals)):
        out[i] = np.dot(wr, vals[i - width:i + 1])
    return pd.Series(out, index=series.index).dropna()


def min_ffd_d(series, ds=None, p_thresh=0.05, thresh=1e-5):
    """Smallest d in `ds` whose FFD series is stationary (ADF p < p_thresh).
    Returns (d, adf_pvalue, corr_to_original). Falls back to d=1.0 if none pass."""
    if ds is None:
        ds = np.round(np.arange(0.0, 1.01, 0.05), 2)
    for d in ds:
        fd = frac_diff_ffd(series, d, thresh)
        if len(fd) < 20:
            continue
        pval = adfuller(fd.values, maxlag=1, regression="c", autolag=None)[1]
        if pval < p_thresh:
            corr = float(np.corrcoef(fd.values, series.loc[fd.index].values)[0, 1])
            return float(d), float(pval), corr
    return 1.0, np.nan, 0.0
