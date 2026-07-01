import numpy as np
import pandas as pd
from src.validation.cv import purged_kfold_splits


def _t1(n=200, span=5):
    # each event starts at bar i and its label ends `span` bars later (overlapping labels)
    idx = pd.date_range("2026-01-01", periods=n, freq="h", tz="UTC")
    ends = idx.to_series().shift(-span).bfill()
    return pd.Series(ends.values, index=idx)


def test_train_test_disjoint():
    t1 = _t1()
    for tr, te in purged_kfold_splits(t1, n_splits=5):
        assert len(np.intersect1d(tr, te)) == 0


def test_no_training_label_overlaps_test_span():
    t1 = _t1(span=5)
    t0v, t1v = t1.index.values, t1.values
    for tr, te in purged_kfold_splits(t1, n_splits=5, embargo_pct=0.0):
        test_start, test_end = t0v[te[0]], t1v[te].max()
        for i in tr:
            overlaps = (t1v[i] >= test_start) and (t0v[i] <= test_end)
            assert not overlaps, f"train idx {i} leaks into test span"


def test_embargo_drops_samples_after_test():
    t1 = _t1(n=200, span=1)
    # with embargo, fewer train samples survive than with no embargo
    n_no = sum(len(tr) for tr, _ in purged_kfold_splits(t1, 5, embargo_pct=0.0))
    n_emb = sum(len(tr) for tr, _ in purged_kfold_splits(t1, 5, embargo_pct=0.05))
    assert n_emb < n_no
