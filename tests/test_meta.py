import numpy as np
import pandas as pd
from src.model.meta import oof_meta_proba


def test_oof_proba_aligned_and_in_range():
    n = 400
    idx = pd.date_range("2026-01-01", periods=n, freq="h", tz="UTC")
    rng = np.random.default_rng(0)
    X = pd.DataFrame(rng.normal(size=(n, 4)), index=idx, columns=list("abcd"))
    y = pd.Series((X["a"].values + rng.normal(0, 0.5, n) > 0).astype(int), index=idx)
    t1 = pd.Series(idx.to_series().shift(-3).bfill().values, index=idx)
    oof = oof_meta_proba(X, y, t1, n_splits=4)
    valid = oof.dropna()
    assert len(valid) > 150
    assert valid.between(0, 1).all()
