"""Trade journal — the single source of truth the bot writes to and the dashboard reads.

SQLite (stdlib, durable, no deps). Records every LLM prediction and every resulting demo
trade with its outcome, so we can compute honest running stats and prove/​disprove edge.
"""
import os
import sqlite3
import time
from pathlib import Path

DEFAULT_DB = str(Path(__file__).resolve().parent.parent / "bot_journal.db")

# Signal-bot knobs (§5.5 horizon, §5.6 min-sample). Env-overridable, stdlib only.
DEFAULT_HORIZON_SEC = float(os.environ.get("SIGNAL_HORIZON_SEC", "86400"))  # ~24h (§5.5)
MIN_RESOLVED_FOR_RATES = int(os.environ.get("SIGNAL_MIN_RESOLVED", "10"))   # rates 'n/a' below this (§5.6)

SCHEMA = """
CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY, ts REAL, direction TEXT, conf REAL,
    sl_usd REAL, tp_usd REAL, reasoning TEXT, snapshot TEXT,
    ref_price REAL, ref_ts REAL);
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY, pred_id INTEGER, symbol TEXT, direction TEXT,
    lots REAL, entry REAL, sl REAL, tp REAL, ticket INTEGER,
    ts_open REAL, ts_close REAL, exit_price REAL, pnl REAL,
    status TEXT DEFAULT 'open');
"""

# The signals lifecycle table (§6.2). Created ONLY by ensure_signals_table() — not in
# connect() — so the demo bot's bot_journal.db never grows a table it does not use.
# The PARTIAL UNIQUE INDEX is the structural one-active-signal-per-symbol invariant (§4.3):
# a second INSERT with status='active' for a symbol that already has an active row raises
# sqlite3.IntegrityError, which the fire path (§5.2) catches to adopt the existing row.
SIGNALS_SCHEMA = """
CREATE TABLE IF NOT EXISTS signals (
    id                  INTEGER PRIMARY KEY,
    pred_id             INTEGER,
    symbol              TEXT    NOT NULL,
    direction           TEXT    NOT NULL,
    entry               REAL    NOT NULL,
    sl                  REAL    NOT NULL,
    tp                  REAL    NOT NULL,
    sl_usd              REAL    NOT NULL,
    tp_usd              REAL    NOT NULL,
    conf                REAL    NOT NULL,
    why                 TEXT,
    setup_key           TEXT    NOT NULL,
    ts_fired            REAL    NOT NULL,
    horizon_sec         REAL    NOT NULL,
    last_session_price  REAL,
    last_session_ts     REAL,
    status              TEXT    NOT NULL DEFAULT 'active',
    outcome             TEXT,
    reason              TEXT,
    exit_price          REAL,
    r_mult              REAL,
    ts_resolved         REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_signals_one_active
    ON signals(symbol) WHERE status = 'active';
"""


def _migrate_predictions(con):
    """Backward-compatible migration: ensure predictions carries ref_price/ref_ts (review-#2 MED).

    The offline direction-accuracy scorer (bot/score_predictions.py, §8) joins each prediction
    to the subsequently realized H1 move, which needs an ABSOLUTE reference price + timestamp
    persisted at prediction time — without them accuracy is not recoverable from the DB. Older
    signals.db / bot_journal.db files predate these columns, so add them in place.

    SQLite has no `ADD COLUMN IF NOT EXISTS`, so the ALTERs are guarded by inspecting the live
    columns first — idempotent, and a no-op on a DB that already has them (incl. fresh DBs whose
    CREATE in SCHEMA already includes them). Existing rows get NULL ref_price/ref_ts, which the
    scorer counts as unscoreable rather than fabricating a reference.
    """
    cols = {r[1] for r in con.execute("PRAGMA table_info(predictions)").fetchall()}
    if "ref_price" not in cols:
        con.execute("ALTER TABLE predictions ADD COLUMN ref_price REAL")
    if "ref_ts" not in cols:
        con.execute("ALTER TABLE predictions ADD COLUMN ref_ts REAL")
    con.commit()


DEMO_LOGIN_BACKFILL = 109093085  # pre-live rows are all from the demo account


def _migrate_trades(con):
    """Idempotent: ensure trades.account_login exists; backfill NULLs as the demo login.
    Live rows write 30157 via open_trade(account_login=...). Same guarded-ALTER pattern
    as _migrate_predictions."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(trades)").fetchall()}
    if "account_login" not in cols:
        con.execute("ALTER TABLE trades ADD COLUMN account_login INTEGER")
    con.execute("UPDATE trades SET account_login=? WHERE account_login IS NULL",
                (DEMO_LOGIN_BACKFILL,))
    con.commit()


def connect(db=DEFAULT_DB):
    con = sqlite3.connect(db)
    # review-#2 fix (§5.1/§6.2): WAL + busy_timeout for crash-durable concurrent read/write.
    # SHARED SIDE-EFFECT: connect() is also used by the demo bot (run.py) and the Mac
    # dashboard (dashboard.py), so this converts bot_journal.db to WAL too and spawns
    # -wal/-shm sidecars next to the file (needs dir write perms; .gitignore covers them).
    # Kept deliberately — the durability win applies to both DBs. Harmless on :memory:.
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=5000")
    con.executescript(SCHEMA)
    _migrate_predictions(con)   # add ref_price/ref_ts to pre-existing predictions tables
    _migrate_trades(con)        # add account_login to pre-existing trades tables
    return con


def ensure_signals_table(con):
    """Create the signals lifecycle table + the one-active-per-symbol partial unique index.

    Called by the signal bot at startup (never by the demo bot), so bot_journal.db stays
    free of the signals table while the signal bot's own signals.db gets it.
    """
    con.executescript(SIGNALS_SCHEMA)
    con.commit()
    return con


KB_SCHEMA = """
CREATE TABLE IF NOT EXISTS decision_context (
    id INTEGER PRIMARY KEY, pred_id INTEGER, ts REAL,
    rsi REAL, adx REAL, atr REAL, ema_spread REAL,
    hour_utc INTEGER, dow INTEGER, spread_pts REAL, price REAL,
    kb_block TEXT);
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY, ts REAL, version INTEGER, text TEXT, n_closed_at INTEGER);
CREATE TABLE IF NOT EXISTS bot_state (key TEXT PRIMARY KEY, value TEXT);
"""


def ensure_kb_tables(con):
    """Live-bot-only tables (KB + persistent state), opt-in like ensure_signals_table
    so the signal bot's signals.db never grows them."""
    con.executescript(KB_SCHEMA)
    con.commit()
    return con


def set_state(con, key, value):
    con.execute("INSERT INTO bot_state(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    con.commit()


def get_state(con, key, default=None):
    row = con.execute("SELECT value FROM bot_state WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def log_prediction(con, direction, conf, sl_usd, tp_usd, reasoning="", snapshot="", ts=None,
                   ref_price=None, ref_ts=None):
    """Record one LLM look. `ref_price`/`ref_ts` (optional, review-#2 MED) persist the ABSOLUTE
    forming-bar price and its epoch time at prediction, so bot/score_predictions.py can later
    join the call to the realized H1 move. Both default None — existing callers that omit them
    keep working and simply store an unscoreable (NULL) reference."""
    cur = con.execute(
        "INSERT INTO predictions(ts,direction,conf,sl_usd,tp_usd,reasoning,snapshot,ref_price,ref_ts)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (ts or time.time(), direction, conf, sl_usd, tp_usd, reasoning, snapshot, ref_price, ref_ts))
    con.commit()
    return cur.lastrowid


def open_trade(con, pred_id, symbol, direction, lots, entry, sl, tp, ticket, ts=None,
               account_login=None):
    cur = con.execute(
        "INSERT INTO trades(pred_id,symbol,direction,lots,entry,sl,tp,ticket,ts_open,status,"
        "account_login) VALUES(?,?,?,?,?,?,?,?,?,'open',?)",
        (pred_id, symbol, direction, lots, entry, sl, tp, ticket, ts or time.time(),
         account_login))
    con.commit()
    return cur.lastrowid


def close_trade(con, ticket, exit_price, pnl, ts=None):
    con.execute("UPDATE trades SET ts_close=?,exit_price=?,pnl=?,status='closed' WHERE ticket=?",
                (ts or time.time(), exit_price, pnl, ticket))
    con.commit()


def stats(con, account_login=None):
    where, args = "", ()
    if account_login is not None:
        where, args = " AND account_login=?", (account_login,)
    rows = con.execute("SELECT pnl,ts_close FROM trades WHERE status='closed'" + where +
                       " ORDER BY ts_close", args).fetchall()
    pnls = [r[0] for r in rows]
    n, wins = len(pnls), sum(1 for p in pnls if p > 0)
    total = sum(pnls)
    equity, cum = [], 0.0
    for p, t in rows:
        cum += p
        equity.append({"ts": t, "equity": round(cum, 2)})
    open_n = con.execute("SELECT COUNT(*) FROM trades WHERE status='open'" + where,
                         args).fetchone()[0]
    return {
        "closed_trades": n,
        "open_trades": open_n,
        "win_rate": round(wins / n * 100, 1) if n else 0.0,
        "total_pnl": round(total, 2),
        "avg_pnl": round(total / n, 3) if n else 0.0,
        "equity_curve": equity,
    }


# --------------------------------------------------------------------------------------
# Signals lifecycle (§5.2 fire path, §5.3 rehydrate, §5.5 resolution, §5.6 scoreboard).
# The signal bot is READ-ONLY: outcomes are inferred from polled bar High/Low and live
# ONLY in this table (trades/open_trade/close_trade are never used by the signal bot).
# --------------------------------------------------------------------------------------

_SIGNAL_COLS = (
    "id", "pred_id", "symbol", "direction", "entry", "sl", "tp", "sl_usd", "tp_usd",
    "conf", "why", "setup_key", "ts_fired", "horizon_sec", "last_session_price",
    "last_session_ts", "status", "outcome", "reason", "exit_price", "r_mult", "ts_resolved",
)


def _rows_as_dicts(cur):
    """Map a cursor's rows to dicts using its own description — no global row_factory
    mutation (so stats()/the demo bot keep their positional tuple access)."""
    names = [d[0] for d in cur.description]
    return [dict(zip(names, row)) for row in cur.fetchall()]


def log_signal(con, p, symbol, entry, sl, tp, pred_id=None, setup_key=None,
               horizon_sec=DEFAULT_HORIZON_SEC, ts=None,
               last_session_price=None, last_session_ts=None):
    """Durably INSERT a fired signal as status='active' and COMMIT (§5.2 step 2), returning id.

    `p` is the predictor dict (direction, conf, sl_usd, tp_usd, why); `entry`/`sl`/`tp` are the
    absolute prices from bot.pricing.sl_tp_prices. Raises sqlite3.IntegrityError if the symbol
    already owns an active signal (the partial unique index) — the caller adopts the live row.
    """
    ts = time.time() if ts is None else ts
    if setup_key is None:
        setup_key = f"{symbol}:{p['direction']}"
    if last_session_price is None:
        last_session_price, last_session_ts = entry, ts
    cur = con.execute(
        "INSERT INTO signals(pred_id,symbol,direction,entry,sl,tp,sl_usd,tp_usd,conf,why,"
        "setup_key,ts_fired,horizon_sec,last_session_price,last_session_ts,status) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'active')",
        (pred_id, symbol, p["direction"], entry, sl, tp, p["sl_usd"], p["tp_usd"],
         p["conf"], p.get("why", ""), setup_key, ts, horizon_sec,
         last_session_price, last_session_ts))
    con.commit()
    return cur.lastrowid


def load_active_signals(con, symbol=None):
    """Return currently-active signal rows as dicts (all symbols, or one). Used by
    startup rehydration (§5.3, scans ALL active rows) and the ACTIVE tick (§4.5)."""
    if symbol is None:
        cur = con.execute("SELECT * FROM signals WHERE status='active' ORDER BY ts_fired")
    else:
        cur = con.execute(
            "SELECT * FROM signals WHERE status='active' AND symbol=? ORDER BY ts_fired",
            (symbol,))
    return _rows_as_dicts(cur)


def resolve_signal(con, sig_id, outcome, exit_px, r_mult=None, reason=None, ts=None):
    """Mark a signal resolved and COMMIT (§5.5) — this releases the partial-index slot so the
    symbol can fire again. `r_mult` is NET of an estimated round-trip cost (spread+commission)."""
    ts = time.time() if ts is None else ts
    con.execute(
        "UPDATE signals SET status='resolved', outcome=?, exit_price=?, r_mult=?, "
        "reason=?, ts_resolved=? WHERE id=? AND status='active'",
        (outcome, exit_px, r_mult, reason, ts, sig_id))
    con.commit()


def conf_bucket_rates(con):
    """Confidence-bucketed hit-rate (60-69 / 70-79 / 80+), win/(win+loss) per bucket (§5.6),
    so a higher self-rating is visibly NOT a higher hit-rate. EXPIRED is excluded from the
    win/loss denominator (consistent with win_rate_of_resolved). Returns {bucket: {win_pct, n}}."""
    buckets = {"60-69": [0, 0], "70-79": [0, 0], "80+": [0, 0]}  # [wins, losses]
    rows = con.execute(
        "SELECT conf, outcome FROM signals WHERE status='resolved' AND outcome IN ('WIN','LOSS')"
    ).fetchall()
    for conf, outcome in rows:
        if conf is None or conf < 60:
            continue
        key = "60-69" if conf < 70 else ("70-79" if conf < 80 else "80+")
        buckets[key][0 if outcome == "WIN" else 1] += 1
    out = {}
    for key, (w, l) in buckets.items():
        n = w + l
        out[key] = {"win_pct": round(w / n * 100, 1) if n else None, "n": n}
    return out


def signal_stats(con, min_resolved=MIN_RESOLVED_FOR_RATES):
    """Honest scoreboard (§5.6). PRIMARY = all-in mean-R over ALL fired signals (WIN+LOSS+EXPIRED)
    so a net-losing book (underwater EXPIRED signals) can't render as profitable. WIN/(WIN+LOSS)
    is a labelled SECONDARY beside it; EXPIRED mean-R is reported SEPARATELY; one consistent
    W/L/E count set is used everywhere; rates are 'n/a' (None) until min_resolved resolved."""
    rows = con.execute(
        "SELECT outcome, COUNT(*), COALESCE(AVG(r_mult),0) "
        "FROM signals WHERE status='resolved' GROUP BY outcome").fetchall()
    c = {o: (n, r) for o, n, r in rows}
    win = c.get("WIN", (0, 0))[0]
    loss = c.get("LOSS", (0, 0))[0]
    exp = c.get("EXPIRED", (0, 0))[0]
    fired = win + loss + exp                       # ALL fired signals
    wl = win + loss
    all_r = con.execute(
        "SELECT AVG(r_mult) FROM signals WHERE status='resolved'").fetchone()[0]
    exp_r = con.execute(
        "SELECT AVG(r_mult) FROM signals WHERE status='resolved' AND outcome='EXPIRED'"
    ).fetchone()[0]
    enough = fired >= min_resolved
    return {
        "fired": fired, "win": win, "loss": loss, "expired": exp,
        "all_in_expectancy_r": round(all_r, 3) if (enough and all_r is not None) else None,
        "win_rate_of_resolved": round(win / wl * 100, 1) if (enough and wl) else None,
        "expired_r": round(exp_r, 3) if exp_r is not None else None,
        "by_conf": conf_bucket_rates(con),
        "enough": enough,
    }


if __name__ == "__main__":  # runnable self-check
    con = connect(":memory:")
    pid = log_prediction(con, "BUY", 62, 5, 10, "test", ts=1.0)
    open_trade(con, pid, "XAUUSD.stp", "BUY", 0.01, 4000, 3995, 4010, ticket=111, ts=1.0)
    close_trade(con, 111, 4010, +10.0, ts=2.0)
    open_trade(con, pid, "XAUUSD.stp", "SELL", 0.01, 4010, 4015, 4000, ticket=112, ts=3.0)
    close_trade(con, 112, 4015, -5.0, ts=4.0)
    s = stats(con)
    assert s["closed_trades"] == 2, s
    assert s["win_rate"] == 50.0, s
    assert s["total_pnl"] == 5.0, s
    assert s["equity_curve"][-1]["equity"] == 5.0, s
    print("journal self-check OK:", s)
