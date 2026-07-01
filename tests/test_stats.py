import numpy as np
from src.validation.stats import (
    sharpe, psr, expected_max_sharpe, deflated_sharpe, min_backtest_length, pbo)


def test_sharpe_basic():
    assert sharpe([1, 1, 1]) == 0.0  # zero variance
    r = np.array([0.01, -0.005, 0.02, 0.0, 0.015])
    assert abs(sharpe(r) - r.mean() / r.std(ddof=1)) < 1e-12


def test_psr_zero_mean_is_half():
    # Exactly-zero-mean sample -> observed SR = 0 -> PSR(0) = 0.5 exactly.
    rng = np.random.default_rng(0)
    r = rng.normal(0, 1, 5000)
    r = r - r.mean()
    assert abs(psr(r, 0.0) - 0.5) < 0.01


def test_psr_strong_positive_is_high():
    # Construct an exact per-observation SR of 0.1 with T=2000 -> PSR ~ 1.
    rng = np.random.default_rng(1)
    r = rng.normal(0, 1, 2000)
    r = (r - r.mean()) / r.std(ddof=1) + 0.1  # mean 0.1, std ~1 -> SR ~0.1
    assert psr(r, 0.0) > 0.99


def test_expected_max_sharpe_grows_with_trials():
    sr_few = np.linspace(-0.1, 0.1, 5)
    sr_many = np.linspace(-0.1, 0.1, 200)
    assert expected_max_sharpe(sr_many) > expected_max_sharpe(sr_few)


def test_deflated_penalizes_many_trials():
    rng = np.random.default_rng(2)
    r = rng.normal(0.1, 1.0, 1000)
    trials = rng.normal(0, 0.12, 100)  # 100 trials attempted
    assert deflated_sharpe(r, trials) < psr(r, 0.0)


def test_min_backtest_length_anchor():
    # Bailey anchor: N=45 trials, target annual SR 1.0 -> ~5 years
    assert 4.5 < min_backtest_length(45, 1.0) < 5.5
    assert min_backtest_length(100, 1.0) > min_backtest_length(45, 1.0)


def test_pbo_on_noise_is_near_half():
    # THE critical gate test: pure-noise strategies must NOT look like a reliable edge.
    # Average over seeds (single-sample PBO is noisy; winner's curse nudges it >0.5).
    ps = []
    for seed in range(8):
        rng = np.random.default_rng(seed)
        M = rng.normal(0, 0.01, size=(1500, 30))  # 30 edgeless configs
        ps.append(pbo(M, n_blocks=8))
    mean_p = float(np.mean(ps))
    assert 0.4 < mean_p < 0.7, f"PBO on noise should center ~0.5, got mean {mean_p}"


def test_pbo_on_persistent_edge_is_low():
    # Configs with a real, persistent per-column drift: IS-best stays OOS-best -> low PBO.
    rng = np.random.default_rng(4)
    T, N = 1200, 20
    drift = np.linspace(0, 0.01, N)          # constant edge per config
    M = rng.normal(0, 0.005, size=(T, N)) + drift
    assert pbo(M, n_blocks=8) < 0.15
