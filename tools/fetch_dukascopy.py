"""Fetch XAUUSD history from Dukascopy into data/ CSVs (Mac-side; no VPS/MT5 needed).

Dukascopy's XAU/USD feed differs slightly from STMarket in absolute price level, but
strategy edge-detection uses relative moves (EMA/ATR/RSI), and STMarket's real ~38pt
spread is applied in the backtest cost model — so this is fit for purpose."""
import dukascopy_python as d
import dukascopy_python.instruments as inst
from datetime import datetime, timezone

INSTR = inst.INSTRUMENT_FX_METALS_XAU_USD
NOMINAL_SPREAD = 38  # carried column; the real cost is applied by the backtest, not the data

JOBS = [("M1",  d.INTERVAL_MIN_1,  datetime(2026, 1, 1, tzinfo=timezone.utc)),   # 6mo
        ("M5",  d.INTERVAL_MIN_5,  datetime(2024, 7, 1, tzinfo=timezone.utc)),   # 2y
        ("M15", d.INTERVAL_MIN_15, datetime(2022, 7, 1, tzinfo=timezone.utc)),   # 4y
        ("H1",  d.INTERVAL_HOUR_1, datetime(2019, 1, 1, tzinfo=timezone.utc))]   # 7y


def main():
    now = datetime.now(timezone.utc)
    for label, interval, start in JOBS:
        df = d.fetch(INSTR, interval, d.OFFER_SIDE_BID, start, now)
        df = df.rename(columns={"volume": "tick_volume"})
        df["spread"] = NOMINAL_SPREAD
        df.index.name = "time"
        out = f"data/XAUUSD_{label}.csv"
        df[["open", "high", "low", "close", "tick_volume", "spread"]].to_csv(out)
        print(f"[OK] {label}: {len(df)} bars -> {out}  ({df.index[0]} .. {df.index[-1]})")


if __name__ == "__main__":
    main()
