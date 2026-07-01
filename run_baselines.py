"""Phase A: baselines net of 38pt spread, split by regime (Sharpe).
The bull-bias null (buy-hold) is the honest bar; the regime split is the first gate."""
import pandas as pd
from src.data import load_candles
from src import baselines as b

df = load_candles("data/XAUUSD_H1.csv")
cut = pd.Timestamp("2024-01-01", tz="UTC")
REGIMES = [("FULL 7y", df),
           ("PRE-2024 range", df[df.index < cut]),
           ("2024-26 bull", df[df.index >= cut])]
STRATS = [("BuyHold gold", b.buy_hold),
          ("TSMOM(60)", lambda d: b.tsmom(d, 60)),
          ("TSMOM(100)", lambda d: b.tsmom(d, 100)),
          ("MAcross 50/200", b.ma_cross)]

print(f"{'Strategy':16s} " + "".join(f"{r[0]:>16s}" for r in REGIMES) + "   (Sharpe, net of cost)")
for sname, fn in STRATS:
    cells = []
    for _, d in REGIMES:
        st = b.stats(fn(d))
        cells.append(f"{st['sharpe']:+6.2f}/{st['ret']:+7.0f}%")
    print(f"{sname:16s} " + "".join(f"{c:>16s}" for c in cells))
