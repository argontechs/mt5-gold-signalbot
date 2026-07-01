"""Triple-barrier + meta-labeling (López de Prado, AFML Ch.3-4).

CUSUM sampling picks meaningful event bars; the triple barrier (profit-take / stop-loss
/ vertical time limit) resolves each event by first-touch, NET of the round-trip spread;
the meta-label is binary: did the primary model's directional bet win after cost.
"""
import numpy as np
import pandas as pd


def ewm_vol(close, span=50):
    """Past-only EW volatility of returns — sizes the barriers."""
    return close.pct_change().ewm(span=span).std()


def cusum_events(close, threshold):
    """Symmetric CUSUM filter: emit a bar when cumulative log-return breaches +/- threshold."""
    events, s_pos, s_neg = [], 0.0, 0.0
    diff = np.log(close).diff().fillna(0.0)
    for t, x in diff.items():
        s_pos, s_neg = max(0.0, s_pos + x), min(0.0, s_neg + x)
        if s_pos > threshold:
            s_pos = 0.0
            events.append(t)
        elif s_neg < -threshold:
            s_neg = 0.0
            events.append(t)
    return pd.DatetimeIndex(events)


def triple_barrier(df, events, side, pt=1.5, sl=1.0, vert_bars=24, vol_span=50,
                   spread_usd=0.38):
    """First-touch triple-barrier labels for `events`, given the primary `side` (+1/-1).

    Returns a DataFrame indexed by event time with columns:
      t1  = exit time, ret = side-directional P&L in $ NET of round-trip spread,
      bin = 1 if the primary's bet won net of cost else 0 (the meta-label).
    """
    idx = df.index
    c, h, l = df["Close"].to_numpy(), df["High"].to_numpy(), df["Low"].to_numpy()
    vol = ewm_vol(df["Close"], vol_span).to_numpy()
    pos = {t: i for i, t in enumerate(idx)}
    n = len(idx)
    rows = []
    for t0 in events:
        i0 = pos[t0]
        s = int(side.loc[t0]) if hasattr(side, "loc") else int(side)
        if s == 0 or not np.isfinite(vol[i0]) or vol[i0] == 0:
            continue
        entry = c[i0]
        pt_level = entry + s * pt * vol[i0] * entry
        sl_level = entry - s * sl * vol[i0] * entry
        i_end = min(i0 + vert_bars, n - 1)
        exit_price, t1 = c[i_end], idx[i_end]
        for j in range(i0 + 1, i_end + 1):
            if s == 1:
                if h[j] >= pt_level:
                    exit_price, t1 = pt_level, idx[j]; break
                if l[j] <= sl_level:
                    exit_price, t1 = sl_level, idx[j]; break
            else:
                if l[j] <= pt_level:
                    exit_price, t1 = pt_level, idx[j]; break
                if h[j] >= sl_level:
                    exit_price, t1 = sl_level, idx[j]; break
        ret = s * (exit_price - entry) - spread_usd
        rows.append((t0, t1, ret, 1 if ret > 0 else 0))
    return pd.DataFrame(rows, columns=["t0", "t1", "ret", "bin"]).set_index("t0")
