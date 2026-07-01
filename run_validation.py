"""In-sample (older 70%) vs out-of-sample (recent 30%) on the winning timeframe.
The guardrail against curve-fitting: a strategy that only works in-sample is rejected.

Usage: python run_validation.py [TF]   (TF default M15; use the Task 7 winner)"""
import sys
from src.data import load_candles
from src.backtest import prepare, run_backtest

TF = sys.argv[1] if len(sys.argv) > 1 else "M15"
h1 = load_candles("data/XAUUSD_H1.csv")
df = prepare(load_candles(f"data/XAUUSD_{TF}.csv"), h1)

split = int(len(df) * 0.70)
for label, part in [("IN-SAMPLE (older 70%)", df.iloc[:split]),
                    ("OUT-OF-SAMPLE (recent 30%)", df.iloc[split:])]:
    st = run_backtest(part)
    print(f"\n{label}  [{part.index[0].date()} .. {part.index[-1].date()}]")
    print(f"  Return {st['Return [%]']:.2f}%  WinRate {st['Win Rate [%]']:.1f}%  "
          f"PF {st.get('Profit Factor', float('nan')):.2f}  "
          f"Trades {int(st['# Trades'])}  MaxDD {st['Max. Drawdown [%]']:.1f}%  "
          f"Sharpe {st['Sharpe Ratio']:.2f}")
