"""Main loop: on each new closed H1 bar, ask the LLM for a call and (on DEMO) execute it.

SAFETY: ALLOW_LIVE is False. The bot verifies the MT5 account is a DEMO account and
refuses to trade otherwise. It cannot touch real money until this flag is deliberately
flipped — which we only do after results clear the coin-flip bar. Run ON THE VPS.
"""
import os
import sys
import time
from bot import journal, executor
from bot.predictor import build_snapshot, predict
from bot.mt5read import recent_df, resolve_symbol

SYMBOL = "XAUUSD"      # preferred name; resolved at startup (demo=XAUUSD, STMarket=XAUUSD.stp)
LOTS = 0.03
CONF_MIN = 55          # skip low-confidence calls (LLM tested ~coin-flip; be selective)
MAGIC = 770426
POLL_SEC = 60
ALLOW_LIVE = False     # <-- the live kill-switch. Stays False until the gate is passed.

# Opt-in terminal pinning (both default OFF = behavior unchanged). Set these once TWO MT5
# terminals run on the VPS, so the demo bot attaches to ITS terminal and refuses any other account.
DEMO_MT5_PATH = os.environ.get("DEMO_MT5_PATH", "")              # e.g. C:\Program Files\MetaTrader 5\terminal64.exe
DEMO_EXPECTED_LOGIN = os.environ.get("DEMO_EXPECTED_LOGIN", "")  # e.g. 109093085


def _assert_expected_login(actual_login, expected):
    """If `expected` is set, refuse to run on any other account — guards against the demo bot
    attaching to the wrong terminal when the live read-only terminal is also running."""
    if expected and str(actual_login) != str(expected).strip():
        raise SystemExit(f"REFUSING TO RUN: connected account #{actual_login} != "
                         f"DEMO_EXPECTED_LOGIN {expected}. Check DEMO_MT5_PATH points at the demo terminal.")


def main():
    import MetaTrader5 as mt5
    ok = mt5.initialize(path=DEMO_MT5_PATH) if DEMO_MT5_PATH else mt5.initialize()
    if not ok:
        raise SystemExit(f"initialize failed: {mt5.last_error()}")

    sym = resolve_symbol(mt5)
    if not mt5.symbol_select(sym, True):
        raise SystemExit(f"symbol_select({sym}) failed: {mt5.last_error()}")

    acct = mt5.account_info()
    _assert_expected_login(acct.login, DEMO_EXPECTED_LOGIN)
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
    if "--selftest" in sys.argv:  # pure guard check, no MT5 needed
        _assert_expected_login(109093085, "")            # unset -> no-op
        _assert_expected_login(109093085, "109093085")   # match -> ok
        try:
            _assert_expected_login(30157, "109093085")   # mismatch -> must refuse
            raise AssertionError("expected SystemExit on login mismatch")
        except SystemExit:
            pass
        print("run.py self-check OK (opt-in login-pin guard)")
    else:
        main()
