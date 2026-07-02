"""MT5 order execution for the demo bot. The MT5-specific calls run only on the VPS;
the price/filling logic is pure and unit-tested here so it's correct before it trades.

`sl_tp_prices` now lives in bot/pricing.py (order-free) and is re-imported here so the demo
bot keeps calling `executor.sl_tp_prices` exactly as before, while the read-only signal
surface can import the pure function without ever touching this order-placing module.
"""
try:
    from bot.pricing import sl_tp_prices
except ImportError:  # running as `python3 bot/executor.py` (bot/ is on sys.path, not the repo root)
    from pricing import sl_tp_prices


def pick_filling(bitmask):
    """Map symbol_info.filling_mode bitmask -> filling tag. XAUUSD.stp reported 3 (FOK+IOC).
    Prefer IOC (partial-ok) then FOK, else RETURN. This is the #1 cause of rejected orders."""
    if bitmask & 2:      # SYMBOL_FILLING_IOC
        return "IOC"
    if bitmask & 1:      # SYMBOL_FILLING_FOK
        return "FOK"
    return "RETURN"


def place_order(symbol, direction, lots, sl_usd, tp_usd, magic, deviation=20):
    """Place a market order with SL/TP on the (demo) account. Returns (ticket, entry) or (None, err)."""
    import MetaTrader5 as mt5
    info = mt5.symbol_info(symbol)
    tick = mt5.symbol_info_tick(symbol)
    if info is None or tick is None:
        return None, f"no symbol/tick ({mt5.last_error()})"
    entry = tick.ask if direction == "BUY" else tick.bid
    sl, tp = sl_tp_prices(direction, entry, sl_usd, tp_usd)
    fill = {"IOC": mt5.ORDER_FILLING_IOC, "FOK": mt5.ORDER_FILLING_FOK,
            "RETURN": mt5.ORDER_FILLING_RETURN}[pick_filling(info.filling_mode)]
    req = {
        "action": mt5.TRADE_ACTION_DEAL, "symbol": symbol, "volume": float(lots),
        "type": mt5.ORDER_TYPE_BUY if direction == "BUY" else mt5.ORDER_TYPE_SELL,
        "price": entry, "sl": round(sl, info.digits), "tp": round(tp, info.digits),
        "deviation": deviation, "magic": magic, "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": fill, "comment": "llm-bot",
    }
    chk = mt5.order_check(req)
    if chk is None or chk.retcode not in (0, mt5.TRADE_RETCODE_DONE):
        # order_check returns retcode 0 when the request is valid; some builds differ — try send anyway
        pass
    res = mt5.order_send(req)
    if res is None or res.retcode != mt5.TRADE_RETCODE_DONE:
        return None, f"send failed retcode={getattr(res, 'retcode', '?')} ({mt5.last_error()})"
    return res.order, entry


def sync_closed(con, journal, magic, symbol, account_login=None):
    """Find bot trades that MT5 has closed (hit SL/TP) and record their outcome in the journal.

    `account_login`, when given, scopes the open-tickets lookup to that account so a stale
    'open' row belonging to a different account (e.g. a demo-era row still sitting in a live
    journal) is never adopted/closed here. Default None preserves prior (demo bot) behavior.
    """
    import MetaTrader5 as mt5
    from datetime import datetime, timedelta, timezone
    sql = "SELECT ticket FROM trades WHERE status='open'"
    args = ()
    if account_login is not None:
        sql += " AND account_login=?"
        args = (account_login,)
    open_tickets = {r[0] for r in con.execute(sql, args).fetchall()}
    if not open_tickets:
        return
    live = {p.ticket for p in (mt5.positions_get(symbol=symbol) or []) if p.magic == magic}
    frm = datetime.now(timezone.utc) - timedelta(days=7)
    deals = mt5.history_deals_get(frm, datetime.now(timezone.utc)) or []
    for tk in open_tickets - live:  # was open, now gone -> closed
        pnl = sum(d.profit for d in deals if d.position_id == tk)
        exitp = next((d.price for d in deals if d.position_id == tk and d.entry == 1), 0.0)
        journal.close_trade(con, tk, exitp, pnl)


if __name__ == "__main__":  # pure-logic self-checks (no MT5)
    assert pick_filling(3) == "IOC" and pick_filling(1) == "FOK" and pick_filling(0) == "RETURN"
    sl, tp = sl_tp_prices("BUY", 4000, 8, 16)
    assert sl == 3992 and tp == 4016, (sl, tp)
    sl, tp = sl_tp_prices("SELL", 4000, 8, 16)
    assert sl == 4008 and tp == 3984, (sl, tp)
    print("executor pure-logic self-check OK")
