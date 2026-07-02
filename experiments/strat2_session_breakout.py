"""Strategy 2 — London/New York session-open range breakout, net of the real 38pt spread.

Mirrors m30_test.py's data-loading and cost-model conventions (data/XAUUSD_M15.csv via
src.data.load_candles, 38pt/$0.38 total round-trip spread cost, FULL / IN-SAMPLE(pre-2024)
/ RECENT(2024-26) windows) but uses a hand-rolled bar-loop simulator rather than
backtesting.py, because "watch the next N bars for a closing breakout, then enter on
bar N+1's open" doesn't map cleanly onto backtesting.py's per-bar indicator/order model.
Correctness and cost-honesty first; every interpretation choice is called out below and
restated in strat2_results.md.

INTERPRETATION CHOICES (spec did not pin these down exactly):

1. Session-open bars are matched by wall-clock time-of-day (07:00 / 12:30 UTC) against
   the M15 grid, which both land exactly on a bar boundary — no interpolation needed.
   Weekend/holiday-gap days simply have no bar at that time and are skipped naturally.

2. "The next 8 M15 bars (2 hours)" after the open is read as **bar-count**, not
   wall-clock, based: the 8 bars starting at (and including) the session-open bar itself,
   i.e. iloc [open_i, open_i+8). The open bar is included because it's the first bar of
   the session's price action, not "before" the open.

3. Reference range = the two bars immediately preceding the open bar in the DataFrame
   (iloc open_i-2, open_i-1) — same bar-position convention as #2, so it's robust to the
   rare intraday data gap without silently sliding the window in wall-clock time.

4. Spread cost: measured empirically against this repo's own `run_backtest()` harness
   (see below) rather than assumed. A synthetic single-trade backtest with
   spread=0.38/price confirms backtesting.py's `spread` parameter here produces a flat
   -$0.38 round-trip cost, applied ENTIRELY AT ENTRY (fill price worsened by $0.38; the
   exit price is unaffected) — not $0.38 on each leg. This simulator reproduces that
   exact mechanic: entry fill = raw next-bar-open ± $0.38 (adverse direction), SL/TP are
   absolute price levels computed off the raw (un-adjusted) breakout candle / raw entry,
   exactly as `Confluence.next()` in src/backtest.py sets `sl`/`tp` off the raw
   `Close[-1]`, not a spread-adjusted price.

5. SL/TP distance is measured from the RAW next-bar open (the theoretical entry), not
   the spread-adjusted fill — i.e. SL/TP levels are strategy-defined absolute prices,
   spread is purely an execution-cost tax on the fill, layered on top. (This mirrors
   choice #4/how Confluence itself sets levels off a raw reference price.)

6. Volume check: data/XAUUSD_M15.csv's tick_volume column (Dukascopy) is non-zero and
   varies bar-to-bar across the whole file (61,355 unique values over 94,502 rows, range
   0.0027-6.09, no zeros) — verified usable, so the volume-expansion condition IS applied
   (breakout-bar Volume > trailing 20-bar mean Volume), not dropped.

7. Both the ATR14-expansion and Volume-expansion baselines are the TRAILING 20-bar mean
   (`.rolling(20).mean().shift(1)`, i.e. the prior 20 bars, excluding the breakout bar
   itself) — avoids the current bar biasing its own baseline.

8. Max one trade per session-open window is enforced by closing the watch window the
   moment a candle both closes outside the range AND passes the ATR/Volume filters —
   whether or not that breakout actually converts into a fill (e.g. if the window ends
   at the last bar of the dataset). A close-outside-range candle that FAILS the
   ATR/Volume filter does not consume the window; scanning continues for a later
   qualifying bar within the same 8-bar window.

9. One position at a time is enforced globally (not just within a session window): no
   new watch window is opened while a position is open OR while a breakout has been
   detected and is pending its next-bar-open fill.

10. Same-bar SL+TP both touched -> counted as a LOSS (pessimistic), per spec.

11. Equity/Return%/Sharpe/MaxDD% use the same cash=1,000,000 / size_units=10 convention
    as `src/backtest.py`'s `Confluence` (so Return% is on the same footing), but marked
    to market on a DAILY grid (not every M15 bar, for tractability) rather than
    backtesting.py's bar-level equity: for each calendar day present in the window,
    equity = cash + realized PnL of trades closed by that day + unrealized PnL of any
    trade still open, marked at that day's last Close. Sharpe = sqrt(252) *
    mean(daily_return) / std(daily_return) (classic annualized Sharpe, not
    backtesting.py's geometric/day-resampled formula — same daily-return basis, simpler
    formula, clearly a different number, documented here rather than silently matched).
    MaxDD% is the peak-to-trough drawdown of that same daily equity curve. Profit Factor
    is computed from per-trade **dollar** PnL (fixed size_units, so equivalent to a
    points-based PF), not backtesting.py's per-trade %-return-based PF.
"""
import numpy as np
import pandas as pd
from datetime import time
from ta.volatility import AverageTrueRange
from src.data import load_candles

CUT = pd.Timestamp("2024-01-01", tz="UTC")
SPREAD_USD = 0.38
SIZE_UNITS = 10
CASH = 1_000_000
LONDON_OPEN = time(7, 0)
NEWYORK_OPEN = time(12, 30)
WINDOW_BARS = 8   # 2h of M15 bars to watch for a closing breakout (incl. the open bar)
RANGE_BARS = 2    # 30min of M15 bars immediately before the open define the range
ATR_N = 14
ROLL_N = 20
ANNUAL_TRADING_DAYS = 252


def prepare(df):
    out = df.copy()
    out["atr14"] = AverageTrueRange(out["High"], out["Low"], out["Close"], window=ATR_N).average_true_range()
    out["atr14_prior_mean20"] = out["atr14"].rolling(ROLL_N).mean().shift(1)
    out["vol_prior_mean20"] = out["Volume"].rolling(ROLL_N).mean().shift(1)
    return out


def simulate(df, spread_usd=SPREAD_USD):
    """Explicit bar-loop simulator. Returns a DataFrame of closed trades (one row each)."""
    n = len(df)
    if n == 0:
        return pd.DataFrame(columns=["session", "direction", "entry_time", "exit_time",
                                      "entry_price", "exit_price", "outcome", "pnl_pts", "pnl_usd"])
    o = df["Open"].to_numpy(); h = df["High"].to_numpy(); l = df["Low"].to_numpy(); c = df["Close"].to_numpy()
    atr = df["atr14"].to_numpy(); atr_mean = df["atr14_prior_mean20"].to_numpy()
    vol = df["Volume"].to_numpy(); vol_mean = df["vol_prior_mean20"].to_numpy()
    idx = df.index
    times = idx.time
    is_london = times == LONDON_OPEN
    is_ny = times == NEWYORK_OPEN

    trades = []
    position = None   # open trade
    pending = None     # breakout found, waiting to fill at next bar's open
    watch = None        # currently scanning an 8-bar breakout window

    for i in range(n):
        # 1) fill a pending entry at this bar's open
        if pending is not None and pending["entry_idx"] == i:
            d = pending["dir"]
            raw_entry = o[i]
            fill_entry = raw_entry + spread_usd if d == 1 else raw_entry - spread_usd
            position = dict(dir=d, entry_idx=i, entry_time=idx[i], fill_entry=fill_entry,
                             sl=pending["sl"], tp=pending["tp"], session=pending["session"])
            pending = None

        # 2) manage an open position against this bar's High/Low
        if position is not None and i >= position["entry_idx"]:
            d = position["dir"]
            sl, tp = position["sl"], position["tp"]
            hit_sl = (l[i] <= sl) if d == 1 else (h[i] >= sl)
            hit_tp = (h[i] >= tp) if d == 1 else (l[i] <= tp)
            if hit_sl or hit_tp:
                # pessimistic: if both touched in the same bar, count as a loss (SL wins ties)
                exit_price, outcome = (sl, "SL") if hit_sl else (tp, "TP")
                pnl_pts = (exit_price - position["fill_entry"]) * d
                trades.append(dict(session=position["session"],
                                    direction="long" if d == 1 else "short",
                                    entry_time=position["entry_time"], exit_time=idx[i],
                                    entry_price=position["fill_entry"], exit_price=exit_price,
                                    outcome=outcome, pnl_pts=pnl_pts, pnl_usd=pnl_pts * SIZE_UNITS))
                position = None

        # 3) advance an active breakout-watch window
        if position is None and pending is None and watch is not None:
            if i <= watch["end_idx"]:
                if c[i] > watch["hi"]:
                    cand_dir = 1
                elif c[i] < watch["lo"]:
                    cand_dir = -1
                else:
                    cand_dir = 0
                if cand_dir != 0 and atr[i] > atr_mean[i] and vol[i] > vol_mean[i]:
                    sl_level = l[i] if cand_dir == 1 else h[i]
                    if i + 1 < n:
                        raw_entry = o[i + 1]
                        risk = (raw_entry - sl_level) if cand_dir == 1 else (sl_level - raw_entry)
                        if risk > 0:
                            tp_level = raw_entry + 2 * risk if cand_dir == 1 else raw_entry - 2 * risk
                            pending = dict(entry_idx=i + 1, dir=cand_dir, sl=sl_level, tp=tp_level,
                                           session=watch["session"])
                    watch = None  # window consumed either way (qualifying breakout found)
                elif i == watch["end_idx"]:
                    watch = None
            else:
                watch = None

        # 4) maybe open a new watch window at a session-open bar
        if (position is None and pending is None and watch is None
                and i >= RANGE_BARS and i + WINDOW_BARS - 1 < n and (is_london[i] or is_ny[i])):
            hi = h[i - RANGE_BARS:i].max()
            lo = l[i - RANGE_BARS:i].min()
            watch = dict(session="London" if is_london[i] else "NewYork", hi=hi, lo=lo,
                         end_idx=i + WINDOW_BARS - 1)

    return pd.DataFrame(trades)


def _daily_equity(trades, window_df, cash=CASH):
    if len(window_df) == 0:
        return pd.Series([float(cash)])
    daily_close = window_df["Close"].resample("D").last().dropna()
    equity = []
    for day, close in daily_close.items():
        day_end = day + pd.Timedelta(hours=23, minutes=59, seconds=59)
        if len(trades):
            realized = trades.loc[trades["exit_time"] <= day_end, "pnl_usd"].sum()
            open_mask = (trades["entry_time"] <= day_end) & (trades["exit_time"] > day_end)
            unreal = 0.0
            for _, tr in trades[open_mask].iterrows():
                d = 1 if tr["direction"] == "long" else -1
                unreal += (close - tr["entry_price"]) * d * SIZE_UNITS
        else:
            realized, unreal = 0.0, 0.0
        equity.append(cash + realized + unreal)
    return pd.Series(equity, index=daily_close.index)


def _row(window, trades, window_df):
    n_trades = len(trades)
    eq = _daily_equity(trades, window_df)
    ret_pct = (eq.iloc[-1] / eq.iloc[0] - 1) * 100 if len(eq) > 1 else 0.0
    day_ret = eq.pct_change().dropna()
    if len(day_ret) > 1 and day_ret.std(ddof=1) not in (0, np.nan) and not np.isnan(day_ret.std(ddof=1)):
        sharpe = (day_ret.mean() / day_ret.std(ddof=1)) * np.sqrt(ANNUAL_TRADING_DAYS)
    else:
        sharpe = float("nan")
    running_max = eq.cummax()
    dd = (eq / running_max - 1) * 100
    maxdd = dd.min() if len(dd) else 0.0
    if n_trades:
        win_rate = (trades["pnl_usd"] > 0).mean() * 100
        pos = trades.loc[trades["pnl_usd"] > 0, "pnl_usd"].sum()
        neg = abs(trades.loc[trades["pnl_usd"] < 0, "pnl_usd"].sum())
        pf = pos / neg if neg else float("nan")
    else:
        win_rate, pf = float("nan"), float("nan")
    return {
        "Window": window,
        "Return%": round(ret_pct, 2),
        "WinRate%": round(win_rate, 1) if n_trades else float("nan"),
        "PF": round(pf, 2) if n_trades else float("nan"),
        "Trades": n_trades,
        "MaxDD%": round(maxdd, 1),
        "Sharpe": round(sharpe, 2) if not np.isnan(sharpe) else float("nan"),
    }


def main():
    raw = load_candles("data/XAUUSD_M15.csv")
    df = prepare(raw)
    windows = [
        ("FULL", df),
        ("IN-SAMPLE (pre-2024)", df[df.index < CUT]),
        ("RECENT (2024-26)", df[df.index >= CUT]),
    ]
    rows = []
    all_trades = {}
    for wname, part in windows:
        print(f"{wname}: {len(part)} bars "
              f"[{part.index[0].date() if len(part) else 'n/a'} .. "
              f"{part.index[-1].date() if len(part) else 'n/a'}]")
        trades = simulate(part)
        all_trades[wname] = trades
        if len(trades):
            print(f"  sessions: London={int((trades['session']=='London').sum())} "
                  f"NewYork={int((trades['session']=='NewYork').sum())}  "
                  f"long={int((trades['direction']=='long').sum())} "
                  f"short={int((trades['direction']=='short').sum())}")
        rows.append(_row(wname, trades, part))
    out = pd.DataFrame(rows)
    print()
    print(out.to_string(index=False))
    return out, all_trades


if __name__ == "__main__":
    main()
