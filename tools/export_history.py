"""Export XAUUSD.stp history from MT5 to CSV. Run ON THE VPS.
Stdlib only (csv/datetime/time) + MetaTrader5 — no pandas needed.

Uses copy_rates_range (triggers history download for un-synced timeframes) with a
retry/wait loop, because copy_rates_from_pos returns -2 on a timeframe MT5 hasn't
cached yet."""
import csv
import time
from datetime import datetime, timezone
import MetaTrader5 as mt5

SYMBOL = "XAUUSD.stp"
# (label, timeframe, start_utc). Depth balanced against transfer size.
JOBS = [("M1",  mt5.TIMEFRAME_M1,  datetime(2025, 7, 1, tzinfo=timezone.utc)),   # ~1y
        ("M5",  mt5.TIMEFRAME_M5,  datetime(2023, 7, 1, tzinfo=timezone.utc)),   # ~3y
        ("M15", mt5.TIMEFRAME_M15, datetime(2021, 7, 1, tzinfo=timezone.utc)),   # ~5y
        ("H1",  mt5.TIMEFRAME_H1,  datetime(2019, 1, 1, tzinfo=timezone.utc))]   # ~7y


def utc(sec):
    return datetime.fromtimestamp(int(sec), tz=timezone.utc)


if not mt5.initialize():
    raise SystemExit(f"initialize failed: {mt5.last_error()}")
if not mt5.symbol_select(SYMBOL, True):
    raise SystemExit(f"symbol_select failed: {mt5.last_error()}")

now = datetime.now(timezone.utc)
for label, tf, start in JOBS:
    rates = None
    for attempt in range(6):
        rates = mt5.copy_rates_range(SYMBOL, tf, start, now)
        if rates is not None and len(rates) > 0:
            break
        print(f"[..] {label}: attempt {attempt + 1} empty ({mt5.last_error()}); waiting for download...")
        time.sleep(4)
    if rates is None or len(rates) == 0:
        print(f"[WARN] {label}: no data after retries ({mt5.last_error()})")
        continue
    out = f"XAUUSD_{label}.csv"
    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time", "open", "high", "low", "close", "tick_volume", "spread"])
        for r in rates:
            w.writerow([utc(r["time"]).strftime("%Y-%m-%d %H:%M:%S+00:00"),
                        r["open"], r["high"], r["low"], r["close"],
                        r["tick_volume"], r["spread"]])
    print(f"[OK] {label}: {len(rates)} bars -> {out}  ({utc(rates[0]['time'])} .. {utc(rates[-1]['time'])})")

mt5.shutdown()
