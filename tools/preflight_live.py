#!/usr/bin/env python3
"""LIVE-bot preflight (run ON THE VPS, venv python). NO LLM call, NO order placed.
Every check prints PASS/FAIL; exits non-zero on any FAIL. Spec §7."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

CHECKS = []


def check(name, fn):
    try:
        detail = fn()
        CHECKS.append(True)
        print(f"PASS  {name}" + (f" — {detail}" if detail else ""))
    except (Exception, SystemExit) as ex:
        CHECKS.append(False)
        print(f"FAIL  {name} — {ex}")


def main():
    import MetaTrader5 as mt5
    from bot import journal
    from bot.executor import pick_filling
    from bot.live_run import startup_checks, LIVE_LOGIN
    from bot.llm_budget import default_budget
    from bot.risk import LOTS

    sym_box = {}

    def _startup():
        sym_box["sym"] = startup_checks(mt5)   # env+path+login+REAL+AutoTrading+symbol
        return f"symbol {sym_box['sym']}, login {LIVE_LOGIN}"

    check("startup guards (env/terminal/login/REAL/AutoTrading/symbol)", _startup)

    def _filling():
        info = mt5.symbol_info(sym_box["sym"])
        return f"filling_mode={info.filling_mode} -> {pick_filling(info.filling_mode)}, " \
               f"spread={info.spread}pts, digits={info.digits}"

    check("symbol filling/spread", _filling)

    def _margin():
        tick = mt5.symbol_info_tick(sym_box["sym"])
        req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": sym_box["sym"],
               "volume": LOTS, "type": mt5.ORDER_TYPE_BUY, "price": tick.ask,
               "deviation": 20, "magic": 770427, "type_time": mt5.ORDER_TIME_GTC,
               "type_filling": mt5.ORDER_FILLING_IOC}
        chk = mt5.order_check(req)
        if chk is None:
            raise RuntimeError(f"order_check returned None ({mt5.last_error()})")
        if chk.retcode not in (0, getattr(mt5, "TRADE_RETCODE_DONE", 10009)):
            raise RuntimeError(f"retcode {chk.retcode}: {getattr(chk, 'comment', '')}")
        return f"margin ${chk.margin:.2f}, free after ${chk.margin_free:.2f}"

    check(f"order_check margin for {LOTS} lots (NO order sent)", _margin)

    def _db():
        con = journal.ensure_kb_tables(journal.connect())
        cols = {r[1] for r in con.execute("PRAGMA table_info(trades)").fetchall()}
        assert "account_login" in cols, "trades.account_login missing"
        return f"kill_flag={journal.get_state(con, 'kill_flag', '0')}"

    check("journal DB migrated + KB tables", _db)
    check("claude budget file", lambda: default_budget().describe())

    def _telegram():
        # send directly (NOT via notify.send_telegram, which swallows delivery errors) so a
        # bad token/chat_id fails the check with the API's own explanation, e.g. "chat not found"
        import urllib.error
        import urllib.parse
        import urllib.request
        token = os.environ.get("TELEGRAM_TOKEN")
        chat_id = os.environ.get("TELEGRAM_CHAT_ID")
        if not token or not chat_id:
            raise RuntimeError("TELEGRAM_TOKEN and/or TELEGRAM_CHAT_ID not set")
        data = urllib.parse.urlencode({"chat_id": chat_id, "text": "✅ live-bot preflight OK"}).encode()
        try:
            urllib.request.urlopen(urllib.request.Request(
                f"https://api.telegram.org/bot{token}/sendMessage", data=data), timeout=15)
        except urllib.error.HTTPError as e:
            body = e.read()[:200].decode("utf-8", "replace")  # API error text; never contains the token
            raise RuntimeError(f"telegram rejected the send: HTTP {e.code} — {body}") from None
        return "delivered"

    check("telegram ping", _telegram)

    if not all(CHECKS):
        raise SystemExit(f"\nPREFLIGHT FAILED ({CHECKS.count(False)}/{len(CHECKS)} checks)")
    print(f"\nPREFLIGHT OK ({len(CHECKS)} checks) — safe to start bot/live_run.py")


if __name__ == "__main__":
    main()
