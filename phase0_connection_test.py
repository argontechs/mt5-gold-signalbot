"""
Phase 0 - MT5 live-data connection test for XAUUSD.stp
Read-only. Places NO orders. Proves the Python <-> MT5 terminal pipe works.

Run ON THE WINDOWS VPS, with the MT5 terminal open and logged into your
STMarket account, after:  pip install MetaTrader5

    python phase0_connection_test.py
"""

import sys
from datetime import datetime, timezone

try:
    import MetaTrader5 as mt5
except ModuleNotFoundError:
    sys.exit("MetaTrader5 package not found. Run:  pip install MetaTrader5")

PREFERRED_SYMBOL = "XAUUSD.stp"


def die(msg):
    # mt5 calls return None/False on failure (they never raise); last_error()
    # is the only way to see why. ponytail: one exit path, good enough here.
    print(f"\n[FAIL] {msg}")
    print("       last_error:", mt5.last_error())
    mt5.shutdown()
    sys.exit(1)


def fmt_time(epoch):
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# 1) Attach to the already-running, already-logged-in terminal (no password here).
if not mt5.initialize():
    die("mt5.initialize() failed. Is the MT5 terminal open and logged in?")
print("[OK] Connected to MT5 terminal")

term = mt5.terminal_info()
acct = mt5.account_info()
if term is None or acct is None:
    die("Could not read terminal/account info.")

print(f"     terminal: connected={term.connected}  trade_allowed={term.trade_allowed}")
print(f"     account : #{acct.login}  {acct.server}  {acct.currency}  "
      f"balance={acct.balance}  equity={acct.equity}  leverage=1:{acct.leverage}")

if not term.trade_allowed:
    print("     NOTE: AutoTrading is OFF. Fine for this read-only test, but turn it")
    print("           ON (green AlgoTrading button) before the bot places orders.")

# 2) Resolve the gold symbol (don't assume the exact name is right).
sym = PREFERRED_SYMBOL
info = mt5.symbol_info(sym)
if info is None:
    print(f"\n[..] '{sym}' not found directly. Searching for gold symbols...")
    candidates = [s.name for s in (mt5.symbols_get() or [])
                  if "XAU" in s.name.upper() or "GOLD" in s.name.upper()]
    if not candidates:
        die("No XAU/GOLD symbols found at this broker.")
    print("     Gold-like symbols available:", candidates)
    sym = candidates[0]
    print(f"     Falling back to: {sym}")
    info = mt5.symbol_info(sym)

# Must select (enable in Market Watch) before ticks/rates/trades work.
if not mt5.symbol_select(sym, True):
    die(f"symbol_select('{sym}') failed.")

print(f"\n[OK] Symbol: {sym}")
print(f"     digits={info.digits}  point={info.point}  contract_size={info.trade_contract_size}")
print(f"     volume: min={info.volume_min}  max={info.volume_max}  step={info.volume_step}")
print(f"     filling_mode(bitmask)={info.filling_mode}  stops_level={info.trade_stops_level} points")

# 3) Live tick.
tick = mt5.symbol_info_tick(sym)
if tick is None:
    die("symbol_info_tick() returned None.")
spread_pts = round((tick.ask - tick.bid) / info.point)
print(f"\n[OK] Live tick @ {fmt_time(tick.time)}")
print(f"     bid={tick.bid}  ask={tick.ask}  spread={spread_pts} points")

# 4) Recent candles on the timeframes the bot will use.
for label, tf, n in (("M15", mt5.TIMEFRAME_M15, 5), ("H1", mt5.TIMEFRAME_H1, 3)):
    rates = mt5.copy_rates_from_pos(sym, tf, 0, n)
    if rates is None or len(rates) == 0:
        die(f"copy_rates_from_pos({label}) returned nothing.")
    print(f"\n[OK] Last {len(rates)} {label} candles (O/H/L/C):")
    for r in rates:
        print(f"     {fmt_time(r['time'])}  "
              f"{r['open']:.2f} / {r['high']:.2f} / {r['low']:.2f} / {r['close']:.2f}")

print("\n[DONE] Pipe works. We can build the bot on top of this.")
mt5.shutdown()
