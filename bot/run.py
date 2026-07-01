"""Main loop: on each new closed H1 bar, ask the LLM for a call and (on DEMO) execute it.

SAFETY: ALLOW_LIVE is False. The bot verifies the MT5 account is a DEMO account and
refuses to trade otherwise. It cannot touch real money until this flag is deliberately
flipped — which we only do after results clear the coin-flip bar. Run ON THE VPS.
"""
import time
import pandas as pd
from bot import journal, executor
from bot.predictor import build_snapshot, predict
from src.indicators import add_indicators

SYMBOL = "XAUUSD"      # preferred name; resolved at startup (demo=XAUUSD, STMarket=XAUUSD.stp)
LOTS = 0.03
CONF_MIN = 55          # skip low-confidence calls (LLM tested ~coin-flip; be selective)
MAGIC = 770426
POLL_SEC = 60
ALLOW_LIVE = False     # <-- the live kill-switch. Stays False until the gate is passed.


def resolve_symbol(mt5, preferred=SYMBOL):
    """Use `preferred` if the broker has it, else find the first XAU/GOLD symbol."""
    if mt5.symbol_info(preferred) is not None:
        return preferred
    for s in (mt5.symbols_get() or []):
        if "XAU" in s.name.upper() or "GOLD" in s.name.upper():
            return s.name
    return preferred


def recent_df(mt5, sym, n=260):
    rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_H1, 0, n)
    if rates is None or len(rates) < 60:
        return None
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
    df = df.rename(columns={"open": "Open", "high": "High", "low": "Low",
                            "close": "Close", "tick_volume": "Volume"}).set_index("time")
    return add_indicators(df).dropna()


def main():
    import MetaTrader5 as mt5
    if not mt5.initialize():
        raise SystemExit(f"initialize failed: {mt5.last_error()}")

    sym = resolve_symbol(mt5)
    if not mt5.symbol_select(sym, True):
        raise SystemExit(f"symbol_select({sym}) failed: {mt5.last_error()}")

    acct = mt5.account_info()
    is_demo = acct.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO
    if not is_demo and not ALLOW_LIVE:
        raise SystemExit(f"REFUSING TO RUN: account #{acct.login} is not a demo account "
                         f"and ALLOW_LIVE is False. Point MT5 at a demo login first.")
    print(f"[bot] account #{acct.login} ({'DEMO' if is_demo else 'LIVE'}), symbol {sym}, "
          f"{LOTS} lots, conf>={CONF_MIN}. Loop started.")

    con = journal.connect()
    last_bar = None
    while True:
        try:
            df = recent_df(mt5, sym)
            if df is not None:
                closed_bar = df.index[-1]
                if closed_bar != last_bar:            # a new H1 bar has closed
                    last_bar = closed_bar
                    snap, price = build_snapshot(df)
                    p = predict(snap)
                    if p:
                        pid = journal.log_prediction(con, p["direction"], p["conf"],
                                                     p["sl_usd"], p["tp_usd"], p["why"], snap)
                        take = (p["direction"] in ("BUY", "SELL") and p["conf"] >= CONF_MIN
                                and p["sl_usd"] > 0 and p["tp_usd"] > 0)
                        print(f"[{closed_bar}] {p['direction']} conf{p['conf']:.0f} "
                              f"SL{p['sl_usd']:.0f}/TP{p['tp_usd']:.0f} -> "
                              f"{'TRADE' if take else 'skip'} | {p['why'][:60]}")
                        if take:
                            tk, entry = executor.place_order(sym, p["direction"], LOTS,
                                                             p["sl_usd"], p["tp_usd"], MAGIC)
                            if tk:
                                journal.open_trade(con, pid, sym, p["direction"], LOTS,
                                                   entry, *executor.sl_tp_prices(
                                                       p["direction"], entry, p["sl_usd"], p["tp_usd"]), tk)
                                print(f"    opened ticket {tk} @ {entry}")
                            else:
                                print(f"    order rejected: {entry}")
            executor.sync_closed(con, journal, MAGIC, sym)
        except Exception as ex:
            print("[bot] loop error:", ex)
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    main()
