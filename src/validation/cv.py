"""Purged & embargoed cross-validation (López de Prado, AFML Ch.7).

Standard k-fold leaks in time series: training labels that OVERLAP a test label's
time span let the model peek at the test outcome. Purging drops those overlapping
training samples; embargo additionally drops samples right after each test block to
kill serial-correlation leakage. This is what makes model selection honest.
"""
import numpy as np


def purged_kfold_splits(t1, n_splits=5, embargo_pct=0.01):
    """Yield (train_idx, test_idx) positional arrays with purge + embargo.

    t1: pandas Series indexed by event start time t0 (sorted ascending), whose VALUES
        are each event's label end time t1. (Overlapping labels are the whole point.)
    """
    n = len(t1)
    idx = np.arange(n)
    t0_vals = t1.index.values          # event start times
    t1_vals = t1.values                # event end times
    embargo = int(n * embargo_pct)

    for block in np.array_split(idx, n_splits):
        test_idx = block
        test_start = t0_vals[block[0]]
        test_end = t1_vals[block].max()

        train_mask = np.ones(n, dtype=bool)
        train_mask[block[0]:block[-1] + 1] = False
        # purge: drop any train event whose [t0, t1] overlaps [test_start, test_end]
        overlap = (t1_vals >= test_start) & (t0_vals <= test_end)
        train_mask &= ~overlap
        # embargo: drop `embargo` samples immediately after the test block
        emb_end = min(block[-1] + 1 + embargo, n)
        train_mask[block[-1] + 1:emb_end] = False

        yield idx[train_mask], test_idx
