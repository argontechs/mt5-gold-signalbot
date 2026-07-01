"""Iteration 1 experiment: trailing-stop trend-ride exit vs the fixed-TP baseline,
on H1 and (resampled) H4, with in-sample / out-of-sample split. OOS is the gate."""
from src.data import load_candles
from src.backtest import prepare, run_backtest
from src.trend_ride import run_trail

AGG = {"Open": "first", "High": "max", "Low": "min",
       "Close": "last", "Volume": "sum", "spread": "last"}


def resample(df, rule):
    return df.resample(rule).agg(AGG).dropna()


def report(name, df, runner):
    split = int(len(df) * 0.70)
    for label, part in [("IS ", df.iloc[:split]), ("OOS", df.iloc[split:])]:
        st = runner(part)
        print(f"  {name:14s} {label}: Ret {st['Return [%]']:+6.2f}%  "
              f"Win {st['Win Rate [%]']:4.1f}%  PF {st.get('Profit Factor', float('nan')):.2f}  "
              f"Trades {int(st['# Trades']):5d}  Sharpe {st['Sharpe Ratio']:+.2f}")


h1 = load_candles("data/XAUUSD_H1.csv")
df_h1 = prepare(h1, h1)
h4 = resample(h1, "4h")
df_h4 = prepare(h4, h4)

print("BASELINE (fixed 2R TP):")
report("H1-fixedTP", df_h1, run_backtest)
report("H4-fixedTP", df_h4, run_backtest)
print("\nITER1 (ATR trailing stop):")
report("H1-trail", df_h1, run_trail)
report("H4-trail", df_h4, run_trail)
