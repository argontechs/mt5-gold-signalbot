"""Account-snapshot builder (§6.3) — READ-ONLY, NEVER trades.

Builds the account-snapshot dict that terminal B (ForexVPS) pushes to the private
dashboard each cycle, from three READ-ONLY MT5 calls:

    account_info()          -> balance / equity / margin / leverage / read-only flag
    positions_get()         -> open_positions[]
    history_deals_get(a,b)  -> closed_deals[] + realized P&L over the window

The `mt5` handle is passed IN (dependency-injected), so this module imports NO
MetaTrader5 and NO pandas — the read-only surface's top-level import graph stays
broker/pandas-free (tools/check_readonly_imports.py). It holds NO order-placement
code and no broker-login call-site (the merge gate tools/no_order_code.sh scans it).

Timezone correction (review-#2 MED, §4.6). MT5 tick/deal/position timestamps are
BROKER SERVER TIME (STMarket GMT+2/+3), not UTC. Every broker timestamp emitted
here (`open_positions[].time_open`, `closed_deals[].time_close`) is converted to
UTC by subtracting the `server_offset` the CALLER supplies. This function does NOT
recompute the offset (that is computed once at startup as
`median(tick.time - time.time())` and re-checked on reconnect); it only APPLIES it,
so a single authority owns the clock. The top-level `timestamp` is the VPS's own
UTC read-clock (`time.time()`, already UTC), not a broker time.

Output shape is the spec's §6.3 exactly, which is what dashboard/server.py's
`validate_snapshot()` enforces on ingest:

    schema, timestamp, push_interval_s,
    account{login, server, currency, read_only_soft, balance, equity, margin,
            margin_free, margin_level, floating_pnl, leverage},
    open_positions[]{ticket, symbol, type, volume, price_open, price_current,
                     sl, tp, profit, swap, time_open},
    closed_deals[]{deal_id, position_id, symbol, type, volume, price, profit,
                   commission, swap, time_close},
    realized{window_days, realized_pnl, deal_count}

(The task brief's field paraphrase maps onto these: `free_margin`->`margin_free`,
`positions[]`->`open_positions`, `closed_recent[]`->`closed_deals`,
`realized_pnl`->`realized.realized_pnl`, `server_time_utc`/`generated_at`->`timestamp`.)
"""
import time
from datetime import datetime, timedelta, timezone

SCHEMA_VERSION = 1
DEFAULT_PUSH_INTERVAL_S = 45   # §6.3 display-only; staleness uses receiver received_at (§7.5)
DEFAULT_WINDOW_DAYS = 30       # §6.3 realized-P&L look-back


def _to_utc(broker_ts, server_offset):
    """Convert a BROKER server-time epoch to a UTC epoch (int).

    offset == median(tick.time - time.time()); broker clock runs AHEAD of UTC by
    ~offset (GMT+2/+3), so UTC = broker_ts - offset (§4.6). Returns an int epoch.
    """
    return int(round(float(broker_ts) - float(server_offset)))


def _side(mt5, t, buy_const):
    """Map an MT5 buy/sell enum to the 'buy'/'sell' the dashboard allowlist expects."""
    return "buy" if t == getattr(mt5, buy_const, 0) else "sell"


def build_account_snapshot(mt5, server_offset,
                           push_interval_s=DEFAULT_PUSH_INTERVAL_S,
                           window_days=DEFAULT_WINDOW_DAYS):
    """Build the §6.3 account-snapshot dict from READ-ONLY MT5 reads.

    `server_offset` (seconds) is supplied by the caller and APPLIED to every broker
    timestamp; it is never recomputed here. Raises ValueError if account_info() is
    None (terminal up but not logged in — fail-closed, the caller hard-exits).
    """
    acct = mt5.account_info()
    if acct is None:
        raise ValueError("account_info() is None — terminal not logged in")

    balance = float(acct.balance)
    equity = float(acct.equity)
    margin = float(acct.margin)

    account = {
        "login": int(acct.login),
        "server": str(acct.server),
        "currency": str(acct.currency),
        # trade_allowed == False is a SOFT read-only heuristic — labelled as such, never
        # asserted as "confirmed read-only" (§7.1.3). The real guarantee is the investor login.
        "read_only_soft": not bool(acct.trade_allowed),
        "balance": balance,
        "equity": equity,
        "margin": margin,
        "margin_free": float(acct.margin_free),
        # percent; null when margin == 0 (MT5 reports 0, which would read as "no margin used")
        "margin_level": (float(acct.margin_level) if margin else None),
        "floating_pnl": round(equity - balance, 2),   # §6.3: equity - balance
        "leverage": float(getattr(acct, "leverage", 0) or 0),
    }

    # --- open positions (broker time_open -> UTC) ---------------------------------
    pos_buy = "POSITION_TYPE_BUY"
    open_positions = []
    for p in (mt5.positions_get() or []):
        open_positions.append({
            "ticket": int(p.ticket),
            "symbol": str(p.symbol),
            "type": _side(mt5, p.type, pos_buy),
            "volume": float(p.volume),
            "price_open": float(p.price_open),
            "price_current": float(p.price_current),
            "sl": float(p.sl),
            "tp": float(p.tp),
            "profit": float(p.profit),
            "swap": float(getattr(p, "swap", 0.0) or 0.0),
            "time_open": _to_utc(p.time, server_offset),
        })

    # --- closed deals over the window (broker time -> UTC), newest-first ----------
    # MT5 interprets this range in the terminal's SERVER time (ahead of UTC), so a UTC "now"
    # upper bound silently drops the most-recent deals. Pad to_dt a day forward to capture them
    # (no future deals exist); each deal's real time_close is still tagged in UTC below.
    to_dt = datetime.now(timezone.utc) + timedelta(days=1)
    from_dt = to_dt - timedelta(days=window_days + 1)
    deals = list(mt5.history_deals_get(from_dt, to_dt) or [])

    deal_buy = getattr(mt5, "DEAL_TYPE_BUY", 0)
    deal_sell = getattr(mt5, "DEAL_TYPE_SELL", 1)
    out_entry = getattr(mt5, "DEAL_ENTRY_OUT", 1)
    # Realized trades = closing (OUT) deals of an actual buy/sell (exclude balance/credit ops).
    closing = [d for d in deals
               if getattr(d, "type", None) in (deal_buy, deal_sell)
               and getattr(d, "entry", out_entry) == out_entry]
    closing.sort(key=lambda d: float(d.time), reverse=True)  # newest-first (§7.5)

    closed_deals = []
    realized_pnl = 0.0
    for d in closing:
        profit = float(d.profit)
        commission = float(getattr(d, "commission", 0.0) or 0.0)
        swap = float(getattr(d, "swap", 0.0) or 0.0)
        realized_pnl += profit + commission + swap
        closed_deals.append({
            "deal_id": int(d.ticket),
            "position_id": int(d.position_id),
            "symbol": str(d.symbol),
            "type": _side(mt5, d.type, "DEAL_TYPE_BUY"),
            "volume": float(d.volume),
            "price": float(d.price),
            "profit": profit,
            "commission": commission,
            "swap": swap,
            "time_close": _to_utc(d.time, server_offset),
        })

    return {
        "schema": SCHEMA_VERSION,
        "timestamp": int(time.time()),      # VPS UTC read-clock (display only, §7.5)
        "push_interval_s": push_interval_s,
        "account": account,
        "open_positions": open_positions,
        "closed_deals": closed_deals,
        "realized": {
            "window_days": window_days,
            "realized_pnl": round(realized_pnl, 2),
            "deal_count": len(closed_deals),
        },
    }


# ---------------------------------------------------------------------------
# Standalone self-check with a FAKE mt5 (no MetaTrader5, no pandas, no network).
#   python3 bot/snapshot.py
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    class _Acct:
        login = 1234567
        server = "STMarket-Live"
        currency = "USD"
        trade_allowed = False
        balance = 10250.40
        equity = 10180.15
        margin = 220.00
        margin_free = 9960.15
        margin_level = 4627.3
        leverage = 100

    class _Pos:
        def __init__(self, **k):
            self.__dict__.update(k)

    class _FakeMT5:
        POSITION_TYPE_BUY = 0
        DEAL_TYPE_BUY = 0
        DEAL_TYPE_SELL = 1
        DEAL_ENTRY_OUT = 1

        def __init__(self, acct, positions, deals):
            self._acct, self._positions, self._deals = acct, positions, deals

        def account_info(self):
            return self._acct

        def positions_get(self):
            return self._positions

        def history_deals_get(self, a, b):
            return self._deals

    OFFSET = 10800  # broker is GMT+3 == 3h ahead of UTC
    pos = _Pos(ticket=55512345, symbol="XAUUSD.stp", type=0, volume=0.10,
               price_open=2325.40, price_current=2324.70, sl=2318.00, tp=2340.00,
               profit=-7.00, swap=-0.35, time=1719800000)          # broker epoch
    deal = _Pos(ticket=44490011, position_id=55510000, symbol="XAUUSD.stp", type=1,
                volume=0.10, price=2331.10, profit=18.50, commission=-0.70, swap=-0.20,
                entry=1, time=1719790000)                          # broker epoch
    entry_deal = _Pos(ticket=44490010, position_id=55510000, symbol="XAUUSD.stp", type=0,
                      volume=0.10, price=2312.60, profit=0.0, commission=-0.70, swap=0.0,
                      entry=0, time=1719700000)                    # opening deal -> excluded

    snap = build_account_snapshot(_FakeMT5(_Acct(), [pos], [entry_deal, deal]), OFFSET)

    assert snap["schema"] == 1
    assert snap["push_interval_s"] == 45
    a = snap["account"]
    assert a["login"] == 1234567 and a["server"] == "STMarket-Live" and a["currency"] == "USD"
    assert a["read_only_soft"] is True                              # trade_allowed False -> soft RO
    assert abs(a["floating_pnl"] - (10180.15 - 10250.40)) < 1e-9    # equity - balance
    assert a["margin_level"] == 4627.3

    op = snap["open_positions"][0]
    assert op["type"] == "buy" and op["ticket"] == 55512345
    assert op["time_open"] == 1719800000 - OFFSET                   # broker -> UTC

    cds = snap["closed_deals"]
    assert len(cds) == 1                                            # opening (entry=0) excluded
    assert cds[0]["type"] == "sell" and cds[0]["deal_id"] == 44490011
    assert cds[0]["time_close"] == 1719790000 - OFFSET             # broker -> UTC
    assert abs(snap["realized"]["realized_pnl"] - (18.50 - 0.70 - 0.20)) < 1e-9
    assert snap["realized"]["deal_count"] == 1 and snap["realized"]["window_days"] == 30

    # margin == 0 -> margin_level is null (not 0)
    class _A0(_Acct):
        margin = 0.0
    snap0 = build_account_snapshot(_FakeMT5(_A0(), [], []), OFFSET)
    assert snap0["account"]["margin_level"] is None
    assert snap0["open_positions"] == [] and snap0["closed_deals"] == []
    assert snap0["realized"]["deal_count"] == 0

    print("snapshot self-check OK — §6.3 shape + broker->UTC offset applied")
