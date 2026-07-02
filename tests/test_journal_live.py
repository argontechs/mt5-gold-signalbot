"""Live-bot journal extensions: account_login migration, KB tables, bot_state."""
from bot import journal


def _con():
    return journal.connect(":memory:")


def test_trades_migration_adds_and_backfills_account_login():
    con = _con()
    cols = {r[1] for r in con.execute("PRAGMA table_info(trades)").fetchall()}
    assert "account_login" in cols
    # a pre-existing row (simulating demo era) gets backfilled on re-migrate
    con.execute("INSERT INTO trades(pred_id,symbol,direction,lots,entry,sl,tp,ticket,ts_open,status)"
                " VALUES(1,'XAUUSD','BUY',0.03,4000,3995,4010,7,1.0,'open')")
    con.execute("UPDATE trades SET account_login=NULL")
    journal._migrate_trades(con)   # idempotent + backfills NULLs
    assert con.execute("SELECT account_login FROM trades").fetchone()[0] == 109093085
    journal._migrate_trades(con)   # second run: no error, no change
    assert con.execute("SELECT account_login FROM trades").fetchone()[0] == 109093085


def test_open_trade_records_account_login_and_stats_filters_on_it():
    con = _con()
    journal.open_trade(con, 1, "XAUUSD.stp", "BUY", 0.03, 4000, 3995, 4010, ticket=1,
                       ts=1.0, account_login=30157)
    journal.open_trade(con, 2, "XAUUSD.stp", "SELL", 0.03, 4000, 4005, 3990, ticket=2,
                       ts=1.0, account_login=109093085)
    journal.close_trade(con, 1, 4010, +30.0, ts=2.0)
    journal.close_trade(con, 2, 4005, -15.0, ts=2.0)
    assert journal.stats(con)["closed_trades"] == 2                       # unchanged default
    live = journal.stats(con, account_login=30157)
    assert live["closed_trades"] == 1 and live["total_pnl"] == 30.0


def test_kb_tables_optin_and_state_roundtrip():
    con = _con()
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "bot_state" not in names                     # NOT created by plain connect()
    journal.ensure_kb_tables(con)
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"decision_context", "lessons", "bot_state"} <= names
    assert journal.get_state(con, "kill_flag") is None
    assert journal.get_state(con, "kill_flag", "0") == "0"
    journal.set_state(con, "kill_flag", "1")
    journal.set_state(con, "kill_flag", "2")            # upsert
    assert journal.get_state(con, "kill_flag") == "2"
