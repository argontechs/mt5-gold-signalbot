"""Meta-labeling model: out-of-fold P(win) from a purged-CV LightGBM.

The primary rule owns the SIDE; this model only learns whether a given signal is worth
taking. Predictions are strictly out-of-fold (purged + embargoed), so the P(win) a trade
sees was produced by a model that never trained on any overlapping label — no leakage.
"""
import numpy as np
import pandas as pd
from lightgbm import LGBMClassifier
from src.validation.cv import purged_kfold_splits

DEFAULT_PARAMS = dict(n_estimators=200, num_leaves=15, learning_rate=0.05,
                      min_child_samples=50, subsample=0.8, colsample_bytree=0.8,
                      reg_lambda=1.0, random_state=0, n_jobs=-1, verbose=-1)


def oof_meta_proba(X, y, t1, n_splits=6, embargo_pct=0.02, params=None):
    """Return a Series of out-of-fold P(win), aligned to X.index. NaN where no fold
    produced a prediction. X, y, t1 must share the same (chronological) index."""
    params = {**DEFAULT_PARAMS, **(params or {})}
    oof = pd.Series(np.nan, index=X.index)
    for tr, te in purged_kfold_splits(t1, n_splits=n_splits, embargo_pct=embargo_pct):
        if len(np.unique(y.iloc[tr])) < 2:   # degenerate fold, skip
            continue
        m = LGBMClassifier(**params)
        m.fit(X.iloc[tr].to_numpy(), y.iloc[tr].to_numpy())
        oof.iloc[te] = m.predict_proba(X.iloc[te].to_numpy())[:, 1]
    return oof
