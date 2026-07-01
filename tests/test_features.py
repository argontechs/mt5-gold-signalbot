import numpy as np
from src.features.build import build_features
from src.data import load_candles


def test_features_present_and_finite():
    df = load_candles("data/XAUUSD_H1.csv").iloc[:3000]
    f = build_features(df)
    assert len(f) > 2000
    assert np.isfinite(f.to_numpy()).all()


def test_no_lookahead():
    # THE causality test: a feature at bar t must not change when FUTURE bars are added.
    df = load_candles("data/XAUUSD_H1.csv").iloc[:3000]
    f_full = build_features(df)
    f_short = build_features(df.iloc[:2200])
    common = f_full.index.intersection(f_short.index)
    assert len(common) > 1500
    assert np.allclose(f_full.loc[common].to_numpy(),
                       f_short.loc[common].to_numpy(), equal_nan=True)
