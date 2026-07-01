"""Significance & overfitting statistics — the pass/fail gate (López de Prado / Bailey).

The whole point: reject false edges. Every function is unit-tested, and PBO is proven
to return ~0.5 (pure chance) on random-noise strategies before we trust it on gold.

All Sharpes here are PER-OBSERVATION (de-annualize before use), except
min_backtest_length which takes an annualized target.
"""
import numpy as np
from itertools import combinations
from scipy.stats import norm, skew, kurtosis

GAMMA = 0.5772156649015329  # Euler-Mascheroni


def sharpe(returns):
    r = np.asarray(returns, float)
    r = r[~np.isnan(r)]
    if len(r) < 2:
        return 0.0
    sd = r.std(ddof=1)
    return 0.0 if sd == 0 else float(r.mean() / sd)


def psr(returns, sr_benchmark=0.0):
    """Probabilistic Sharpe Ratio: P(true SR > benchmark) given skew/kurtosis and T.
    Returns a probability in [0,1]. Per-observation Sharpe."""
    r = np.asarray(returns, float)
    r = r[~np.isnan(r)]
    T = len(r)
    if T < 3:
        return np.nan
    sr = sharpe(r)
    sk = float(skew(r))
    ku = float(kurtosis(r, fisher=False))  # Pearson (normal = 3)
    denom = 1.0 - sk * sr + ((ku - 1.0) / 4.0) * sr * sr
    if denom <= 0:
        return np.nan
    return float(norm.cdf((sr - sr_benchmark) * np.sqrt(T - 1) / np.sqrt(denom)))


def expected_max_sharpe(sr_trials):
    """Expected MAX per-observation Sharpe under the null across N independent trials
    (Bailey & López de Prado). This is the benchmark the real Sharpe must exceed."""
    sr_trials = np.asarray(sr_trials, float)
    N = len(sr_trials)
    if N < 2:
        return 0.0
    var_sr = np.var(sr_trials, ddof=1)
    return float(np.sqrt(var_sr) * (
        (1 - GAMMA) * norm.ppf(1 - 1.0 / N) + GAMMA * norm.ppf(1 - 1.0 / (N * np.e))))


def deflated_sharpe(returns, sr_trials):
    """Deflated Sharpe Ratio: PSR against the expected-max-Sharpe-under-null benchmark.
    sr_trials = per-observation Sharpes of ALL trials attempted (the multiple-testing set).
    Require DSR > 0.95 to call an edge real."""
    return psr(returns, sr_benchmark=expected_max_sharpe(sr_trials))


def min_backtest_length(n_trials, sr_target_annual=1.0):
    """Minimum backtest length (YEARS) needed so the expected-max Sharpe under the null
    doesn't exceed sr_target. Sanity anchor: N=45, SR*=1 -> ~5 years."""
    n_trials = max(int(n_trials), 2)
    z = ((1 - GAMMA) * norm.ppf(1 - 1.0 / n_trials)
         + GAMMA * norm.ppf(1 - np.e ** -1 / n_trials))
    return float((z / sr_target_annual) ** 2)


def _col_sharpe(mat):
    """Per-column per-observation Sharpe of a (rows x configs) P&L matrix."""
    mu = mat.mean(axis=0)
    sd = mat.std(axis=0, ddof=1)
    out = np.zeros_like(mu)
    nz = sd > 0
    out[nz] = mu[nz] / sd[nz]
    return out


def pbo(pnl_matrix, n_blocks=8, eps=1e-6):
    """Probability of Backtest Overfitting via Combinatorially Symmetric CV (Bailey).

    pnl_matrix: T x N per-observation returns for N strategy configs (the trial set).
    Splits rows into n_blocks disjoint blocks, over every half-in/half-out combination
    picks the in-sample-best config, and measures its out-of-sample rank. PBO = fraction
    of combinations where the IS-best config lands below the OOS median (logit <= 0).

    Require PBO < 0.05 to proceed; PBO ~ 0.5 means selection is worthless (or harmful).
    """
    M = np.asarray(pnl_matrix, float)
    T, N = M.shape
    if N < 2:
        return np.nan
    blocks = np.array_split(np.arange(T), n_blocks)
    lambdas = []
    for is_ids in combinations(range(n_blocks), n_blocks // 2):
        is_rows = np.concatenate([blocks[b] for b in is_ids])
        oos_rows = np.concatenate([blocks[b] for b in range(n_blocks) if b not in is_ids])
        n_star = int(np.argmax(_col_sharpe(M[is_rows])))
        oos = _col_sharpe(M[oos_rows])
        # relative OOS rank of the IS-best config (1=worst ... N=best) -> omega in (0,1)
        rank = float(oos.argsort().argsort()[n_star] + 1) / (N + 1)
        rank = min(max(rank, eps), 1 - eps)
        lambdas.append(np.log(rank / (1 - rank)))
    lambdas = np.asarray(lambdas)
    return float(np.mean(lambdas <= 0))
