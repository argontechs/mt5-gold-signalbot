"""M30 vs M15 vs H1 for the Phase-1 Confluence strategy, net of the real 38pt spread.

Extends run_comparison.py's exact methodology (same prepare()/run_backtest() path,
same cost model, same _row metrics) to a new candidate timeframe: M30 (resampled
from M15 — see data/XAUUSD_M30.csv). Phase 1 already showed edge rising monotonically
M1 < M5 < M15 < H1, with H1 the incumbent live timeframe. This asks: does M30 beat H1?

Three windows, reusing the Phase-1 regime-split convention (run_baselines.py /
experiments/iter4_meta.py: CUT = 2024-01-01 UTC — "PRE-2024 range" is the ~5yr
in-sample grind, "2024-26 bull" is the recent regime the live edge must not depend on):
  - FULL       : entire available history for that timeframe
  - IN-SAMPLE  : bars before 2024-01-01 UTC ("PRE-2024 range")
  - RECENT     : bars from 2024-01-01 UTC onward ("2024-26 bull")

M15/M30 data only goes back to 2022-07-01 (M15 source), so their IN-SAMPLE window is
~1.5yr (2022-07..2024-01), not the full 5yr H1 has — noted in the results writeup.
"""
import pandas as pd
from src.data import load_candles
from src.backtest import prepare, run_backtest

CUT = pd.Timestamp("2024-01-01", tz="UTC")


def _row(tf, window, st):
    return {
        "TF": tf, "Window": window,
        "Return%": round(st["Return [%]"], 2),
        "WinRate%": round(st["Win Rate [%]"], 1),
        "PF": round(st.get("Profit Factor", float("nan")), 2),
        "Trades": int(st["# Trades"]),
        "MaxDD%": round(st["Max. Drawdown [%]"], 1),
        "Sharpe": round(st["Sharpe Ratio"], 2),
    }


def main():
    h1 = load_candles("data/XAUUSD_H1.csv")
    rows = []
    for tf in ["M15", "M30", "H1"]:
        entry = load_candles(f"data/XAUUSD_{tf}.csv")
        df = prepare(entry, h1)
        windows = [
            ("FULL", df),
            ("IN-SAMPLE (pre-2024)", df[df.index < CUT]),
            ("RECENT (2024-26)", df[df.index >= CUT]),
        ]
        for wname, part in windows:
            print(f"[{tf}] {wname}: {len(part)} bars "
                  f"[{part.index[0].date() if len(part) else 'n/a'} .. "
                  f"{part.index[-1].date() if len(part) else 'n/a'}]")
            st = run_backtest(part)
            rows.append(_row(tf, wname, st))
    out = pd.DataFrame(rows)
    print()
    print(out.to_string(index=False))
    return out


if __name__ == "__main__":
    main()
