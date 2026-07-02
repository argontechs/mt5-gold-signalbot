"""Preflight — verify the bot can run on THIS VPS + demo, WITHOUT calling the LLM.
Connects, resolves gold, confirms it's a demo, pulls recent bars + indicators, and prints
the exact snapshot the LLM would see. Run on the VPS:  py -m bot.preflight
"""
import os
import MetaTrader5 as mt5
from bot.mt5read import resolve_symbol, recent_df
from bot.predictor import build_snapshot

_PATH = os.environ.get("DEMO_MT5_PATH", "")  # opt-in: pin to the demo terminal if two are running
if not (mt5.initialize(path=_PATH) if _PATH else mt5.initialize()):
    raise SystemExit(f"initialize failed: {mt5.last_error()}")

acct = mt5.account_info()
sym = resolve_symbol(mt5)
mt5.symbol_select(sym, True)
is_demo = acct.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO

print(f"account #{acct.login}  {'DEMO' if is_demo else 'LIVE'}  balance={acct.balance} {acct.currency}")
print(f"resolved gold symbol: {sym}")

df = recent_df(mt5, sym)
if df is None:
    print("[X] could not pull H1 bars for", sym)
else:
    print(f"[OK] pulled {len(df)} H1 bars — latest close {df['Close'].iloc[-1]}, "
          f"RSI {df['rsi'].iloc[-1]:.0f}, ATR {df['atr'].iloc[-1]:.1f}")
    snap, _ = build_snapshot(df)
    print("\n--- snapshot the LLM will receive each hour ---\n" + snap)

print("\nPREFLIGHT", "OK — ready for the bot (needs Claude Code to predict)"
      if (is_demo and df is not None) else "FAILED — see above")
mt5.shutdown()
