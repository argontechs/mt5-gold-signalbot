"""Pure pricing helper — order-free so the READ-ONLY signal surface never imports bot.executor.

`sl_tp_prices` used to live in bot/executor.py (next to the broker calls). It is moved here,
verbatim, so the read-only signal bot can turn a call into absolute SL/TP prices without
importing any code that can place an order. bot/executor.py re-imports it from here for the
demo bot's backward compatibility. Depends on the standard library only (nothing to import).
"""


def sl_tp_prices(direction, entry, sl_usd, tp_usd):
    """Absolute SL/TP prices from the entry and $-distances. BUY: SL below/TP above; SELL mirror."""
    d = 1 if direction == "BUY" else -1
    return entry - d * abs(sl_usd), entry + d * abs(tp_usd)


if __name__ == "__main__":  # pure-logic self-check (no MT5, stdlib only)
    sl, tp = sl_tp_prices("BUY", 4000, 8, 16)
    assert sl == 3992 and tp == 4016, (sl, tp)
    sl, tp = sl_tp_prices("SELL", 4000, 8, 16)
    assert sl == 4008 and tp == 3984, (sl, tp)
    # magnitudes are taken as absolute distances regardless of sign
    sl, tp = sl_tp_prices("BUY", 100, -5, -10)
    assert sl == 95 and tp == 110, (sl, tp)
    print("pricing self-check OK")
