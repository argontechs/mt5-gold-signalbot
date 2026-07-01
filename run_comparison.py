"""Compare timeframes and strategies on real XAUUSD.stp history, with realistic costs.

Confluence (trend) strategy runs on M1/M5/M15/H1. The dedicated Scalper runs on the
fast M1/M5 (a fair test of the scalping thesis). Read which nets the most AFTER the
38-point spread — that's the empirical answer to the M1/M5 vs M15/H1 question."""
import pandas as pd
from src.data import load_candles
from src.backtest import prepare, run_backtest
from src.scalper import add_scalp_indicators, run_scalp_backtest


def _row(strategy, tf, st):
    return {
        "Strategy": strategy, "TF": tf,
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
    for tf in ["M1", "M5", "M15", "H1"]:
        entry = load_candles(f"data/XAUUSD_{tf}.csv")
        df = prepare(entry, h1)
        rows.append(_row("Confluence", tf, run_backtest(df)))
    for tf in ["M1", "M5"]:
        entry = load_candles(f"data/XAUUSD_{tf}.csv")
        rows.append(_row("Scalper", tf, run_scalp_backtest(add_scalp_indicators(entry))))
    print(pd.DataFrame(rows).to_string(index=False))


if __name__ == "__main__":
    main()
