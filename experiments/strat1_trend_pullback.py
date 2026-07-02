"""Strategy 1 -- Trend Following (H1 trend + M15 EMA50 pullback + RSI cross +
engulfing), net of the real 38pt ($0.38) spread.

Implemented as an explicit bar-loop simulator rather than backtesting.py's
`Strategy`/`Backtest` classes (used by run_comparison.py / experiments/m30_test.py
for the Phase-1 Confluence strategy). Reason: this strategy needs (a) a signal
condition that looks back over the last 3 bars for an RSI/50 cross, (b) a strict
two-bar engulfing-candle check, and (c) an exact, auditable pessimistic tie-break
when both SL and TP are touched within the same bar. backtesting.py's built-in
broker does not expose a way to force that exact tie-break rule, so per the task's
explicit fallback clause ("write a simple explicit bar-loop simulator ... if the
library can't express this cleanly -- correctness and cost honesty over framework
fidelity"), this script is a self-contained simulator. It still reuses
`src.data.load_candles` for data loading, applies the same 38pt/$0.38 round-trip
spread convention as `src/backtest.py`, and uses the identical FULL / IN-SAMPLE
(pre-2024) / RECENT (2024-26) window split and CUT date as `experiments/m30_test.py`.

Every interpretation choice made while translating the English spec into exact
bar-index logic is documented in experiments/strat1_results.md, not just in code
comments -- read that file alongside this one.
"""
import numpy as np
import pandas as pd
from ta.trend import EMAIndicator
from ta.momentum import RSIIndicator
from ta.volatility import AverageTrueRange

from src.data import load_candles

CUT = pd.Timestamp("2024-01-01", tz="UTC")
SESSION_START_HOUR = 7   # 07:00 UTC inclusive
SESSION_END_HOUR = 21    # 21:00 UTC exclusive -> last eligible M15 bar is 20:45


# --------------------------------------------------------------------------- #
# Indicators + signal construction (vectorized, computed once over full history
# so rolling/EMA warmup carries continuously across the 2024-01-01 window cut --
# mirrors m30_test.py's prepare-then-slice convention).
# --------------------------------------------------------------------------- #

def _h1_trend_series(h1_df):
    """H1 EMA50 vs EMA200 trend, +1/-1/0, indexed by the timestamp at which each
    completed H1 bar's trend becomes knowable (bar open-time + 1h = bar close).

    NOTE: m30_test.py's own h1_trend feature reindexes an H1 series onto M15 via a
    plain ffill with NO lag adjustment, which is a (minor, undocumented) lookahead
    quirk in that baseline -- an M15 bar sitting inside H1 bar t would see a trend
    value computed off bar t's own (not-yet-closed) close. We deliberately do NOT
    replicate that quirk here; see interpretation choice #2 in strat1_results.md.
    """
    ema50 = EMAIndicator(h1_df["Close"], window=50).ema_indicator()
    ema200 = EMAIndicator(h1_df["Close"], window=200).ema_indicator()
    trend = pd.Series(0, index=h1_df.index, dtype=int)
    trend[ema50 > ema200] = 1
    trend[ema50 < ema200] = -1
    valid_from = h1_df.index + pd.Timedelta(hours=1)
    return pd.DataFrame({"time": valid_from, "trend": trend.values}).dropna()


def prepare(m15_df, h1_df):
    df = m15_df.copy()
    df["ema50"] = EMAIndicator(df["Close"], window=50).ema_indicator()
    df["rsi"] = RSIIndicator(df["Close"], window=14).rsi()
    df["atr"] = AverageTrueRange(df["High"], df["Low"], df["Close"], window=14).average_true_range()
    df["atr_mean20"] = df["atr"].rolling(20).mean()

    h1_sig = _h1_trend_series(h1_df)
    left = df.reset_index().rename(columns={"time": "time"})
    merged = pd.merge_asof(left.sort_values("time"), h1_sig.sort_values("time"),
                            on="time", direction="backward")
    df["h1_trend"] = merged["trend"].values

    # RSI cross-through-50 event bars (vectorized), then "did a cross happen at
    # this bar or either of the previous two" via a 3-bar trailing max.
    cross_up = (df["rsi"] >= 50) & (df["rsi"].shift(1) < 50)
    cross_dn = (df["rsi"] < 50) & (df["rsi"].shift(1) >= 50)
    df["rsi_cross_up_3"] = cross_up.rolling(3, min_periods=1).max().astype(bool)
    df["rsi_cross_dn_3"] = cross_dn.rolling(3, min_periods=1).max().astype(bool)

    o, c = df["Open"], df["Close"]
    po, pc = o.shift(1), c.shift(1)
    df["bull_engulf"] = (c > o) & (pc < po) & (o <= pc) & (c >= po)
    df["bear_engulf"] = (c < o) & (pc > po) & (o >= pc) & (c <= po)

    df["vol_ok"] = df["atr"] > df["atr_mean20"]
    hr = df.index.hour
    df["session_ok"] = (hr >= SESSION_START_HOUR) & (hr < SESSION_END_HOUR)

    df["long_setup"] = (
        (df["h1_trend"] == 1) & (df["Low"] <= df["ema50"]) &
        df["rsi_cross_up_3"] & df["bull_engulf"] & df["vol_ok"] & df["session_ok"]
    )
    df["short_setup"] = (
        (df["h1_trend"] == -1) & (df["High"] >= df["ema50"]) &
        df["rsi_cross_dn_3"] & df["bear_engulf"] & df["vol_ok"] & df["session_ok"]
    )
    return df.dropna(subset=["ema50", "rsi", "atr", "atr_mean20", "h1_trend"])


# --------------------------------------------------------------------------- #
# Explicit bar-loop simulator
# --------------------------------------------------------------------------- #

def simulate(df, spread_usd=0.38, size_units=10, cash=1_000_000.0):
    """One position at a time. Entry at next bar's Open after a signal bar.
    SL/TP resolved intrabar from High/Low starting at (and including) the entry
    bar; if both SL and TP are touched in the same bar, pessimistically counted
    as a LOSS (exit at SL). Any position still open at the last bar of `df` is
    force-closed at that bar's Close (window-boundary mirror of m30_test.py's
    df-slicing + finalize_trades convention)."""
    n = len(df)
    idx = df.index
    o = df["Open"].values
    hi = df["High"].values
    lo = df["Low"].values
    cl = df["Close"].values
    atr = df["atr"].values
    long_setup = df["long_setup"].values
    short_setup = df["short_setup"].values

    equity = np.empty(n)
    trades = []

    realized = 0.0
    in_position = False
    direction = 0
    entry_price = sl = tp = np.nan
    entry_bar = entry_time = None

    i = 0
    while i < n:
        if in_position:
            hit_sl = (lo[i] <= sl) if direction == 1 else (hi[i] >= sl)
            hit_tp = (hi[i] >= tp) if direction == 1 else (lo[i] <= tp)
            if hit_sl or hit_tp:
                # both touched in the same bar -> pessimistic tie-break -> LOSS (exit at SL)
                exit_price = sl if hit_sl else tp
                pnl = size_units * (exit_price - entry_price) * direction - size_units * spread_usd
                trades.append(dict(entry_time=entry_time, exit_time=idx[i],
                                    direction=direction, entry_price=entry_price,
                                    exit_price=exit_price, pnl=pnl,
                                    reason=("SL" if hit_sl else "TP") + ("+both" if (hit_sl and hit_tp) else "")))
                realized += pnl
                in_position = False
                equity[i] = cash + realized
                i += 1
                continue
            else:
                floating = size_units * (cl[i] - entry_price) * direction
                equity[i] = cash + realized + floating
                i += 1
                continue

        # flat: mark equity, then look for a new signal on this bar
        equity[i] = cash + realized
        if i + 1 < n:
            if long_setup[i] or short_setup[i]:
                direction = 1 if long_setup[i] else -1
                entry_price = o[i + 1]
                stop_dist = 1.5 * atr[i]
                tp_dist = 3.0 * atr[i]
                if direction == 1:
                    sl = entry_price - stop_dist
                    tp = entry_price + tp_dist
                else:
                    sl = entry_price + stop_dist
                    tp = entry_price - tp_dist
                entry_bar = i + 1
                entry_time = idx[i + 1]
                in_position = True
        i += 1

    if in_position:
        exit_price = cl[-1]
        pnl = size_units * (exit_price - entry_price) * direction - size_units * spread_usd
        trades.append(dict(entry_time=entry_time, exit_time=idx[-1], direction=direction,
                            entry_price=entry_price, exit_price=exit_price, pnl=pnl,
                            reason="EOD-forced-close(window end)"))
        realized += pnl
        equity[-1] = cash + realized

    equity_s = pd.Series(equity, index=idx)
    trades_df = pd.DataFrame(trades)
    return equity_s, trades_df


# --------------------------------------------------------------------------- #
# Stats (same column set as experiments/m30_test.py's _row / run_comparison.py)
# --------------------------------------------------------------------------- #

def compute_stats(equity_s, trades_df, cash=1_000_000.0):
    n_trades = len(trades_df)
    if n_trades == 0:
        return dict(Return=0.0, WinRate=float("nan"), PF=float("nan"), Trades=0,
                    MaxDD=0.0, Sharpe=float("nan"))

    ret_pct = (equity_s.iloc[-1] - cash) / cash * 100
    dd = 1 - equity_s / equity_s.cummax()
    max_dd = dd.max() * 100

    pnl = trades_df["pnl"]
    win_rate = (pnl > 0).mean() * 100
    gross_win = pnl[pnl > 0].sum()
    gross_loss = -pnl[pnl < 0].sum()
    pf = gross_win / gross_loss if gross_loss > 0 else float("nan")

    day_ret = equity_s.resample("D").last().dropna().pct_change().dropna()
    if len(day_ret) > 1 and day_ret.std(ddof=1) > 0:
        sharpe = day_ret.mean() / day_ret.std(ddof=1) * np.sqrt(252)
    else:
        sharpe = float("nan")

    return dict(Return=ret_pct, WinRate=win_rate, PF=pf, Trades=n_trades,
                MaxDD=max_dd, Sharpe=sharpe)


def _row(strategy, tf, window, st):
    return {
        "Strategy": strategy, "TF": tf, "Window": window,
        "Return%": round(st["Return"], 2),
        "WinRate%": round(st["WinRate"], 1) if st["WinRate"] == st["WinRate"] else float("nan"),
        "PF": round(st["PF"], 2) if st["PF"] == st["PF"] else float("nan"),
        "Trades": int(st["Trades"]),
        "MaxDD%": round(st["MaxDD"], 1),
        "Sharpe": round(st["Sharpe"], 2) if st["Sharpe"] == st["Sharpe"] else float("nan"),
    }


def main():
    m15 = load_candles("data/XAUUSD_M15.csv")
    h1 = load_candles("data/XAUUSD_H1.csv")
    df = prepare(m15, h1)

    windows = [
        ("FULL", df),
        ("IN-SAMPLE (pre-2024)", df[df.index < CUT]),
        ("RECENT (2024-26)", df[df.index >= CUT]),
    ]

    rows = []
    for wname, part in windows:
        print(f"[Strat1] {wname}: {len(part)} bars "
              f"[{part.index[0].date() if len(part) else 'n/a'} .. "
              f"{part.index[-1].date() if len(part) else 'n/a'}]")
        eq, trades = simulate(part)
        st = compute_stats(eq, trades)
        rows.append(_row("Strat1 TrendPullback", "M15/H1", wname, st))

    out = pd.DataFrame(rows)
    print()
    print(out.to_string(index=False))
    return out


if __name__ == "__main__":
    main()
