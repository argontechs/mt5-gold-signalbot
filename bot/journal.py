"""Trade journal — the single source of truth the bot writes to and the dashboard reads.

SQLite (stdlib, durable, no deps). Records every LLM prediction and every resulting demo
trade with its outcome, so we can compute honest running stats and prove/​disprove edge.
"""
import sqlite3
import time
from pathlib import Path

DEFAULT_DB = str(Path(__file__).resolve().parent.parent / "bot_journal.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY, ts REAL, direction TEXT, conf REAL,
    sl_usd REAL, tp_usd REAL, reasoning TEXT, snapshot TEXT);
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY, pred_id INTEGER, symbol TEXT, direction TEXT,
    lots REAL, entry REAL, sl REAL, tp REAL, ticket INTEGER,
    ts_open REAL, ts_close REAL, exit_price REAL, pnl REAL,
    status TEXT DEFAULT 'open');
"""


def connect(db=DEFAULT_DB):
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    return con


def log_prediction(con, direction, conf, sl_usd, tp_usd, reasoning="", snapshot="", ts=None):
    cur = con.execute(
        "INSERT INTO predictions(ts,direction,conf,sl_usd,tp_usd,reasoning,snapshot) VALUES(?,?,?,?,?,?,?)",
        (ts or time.time(), direction, conf, sl_usd, tp_usd, reasoning, snapshot))
    con.commit()
    return cur.lastrowid


def open_trade(con, pred_id, symbol, direction, lots, entry, sl, tp, ticket, ts=None):
    cur = con.execute(
        "INSERT INTO trades(pred_id,symbol,direction,lots,entry,sl,tp,ticket,ts_open,status)"
        " VALUES(?,?,?,?,?,?,?,?,?,'open')",
        (pred_id, symbol, direction, lots, entry, sl, tp, ticket, ts or time.time()))
    con.commit()
    return cur.lastrowid


def close_trade(con, ticket, exit_price, pnl, ts=None):
    con.execute("UPDATE trades SET ts_close=?,exit_price=?,pnl=?,status='closed' WHERE ticket=?",
                (ts or time.time(), exit_price, pnl, ticket))
    con.commit()


def stats(con):
    rows = con.execute("SELECT pnl,ts_close FROM trades WHERE status='closed' ORDER BY ts_close").fetchall()
    pnls = [r[0] for r in rows]
    n, wins = len(pnls), sum(1 for p in pnls if p > 0)
    total = sum(pnls)
    equity, cum = [], 0.0
    for p, t in rows:
        cum += p
        equity.append({"ts": t, "equity": round(cum, 2)})
    open_n = con.execute("SELECT COUNT(*) FROM trades WHERE status='open'").fetchone()[0]
    return {
        "closed_trades": n,
        "open_trades": open_n,
        "win_rate": round(wins / n * 100, 1) if n else 0.0,
        "total_pnl": round(total, 2),
        "avg_pnl": round(total / n, 3) if n else 0.0,
        "equity_curve": equity,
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
