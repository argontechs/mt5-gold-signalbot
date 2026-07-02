"""Assert tests for the signals lifecycle + honest scoreboard added to bot/journal.py (Phase 3).

Covers (spec §5.2/§5.3/§5.5/§5.6, §6.2):
  - the one-active-per-symbol partial-unique-index constraint,
  - a full lifecycle log_signal -> load_active_signals -> resolve_signal,
  - signal_stats math on a fixture including EXPIRED (all-in mean-R PRIMARY),
  - the min-resolved 'n/a' gate + empty-safe behaviour,
  - confidence-bucketed hit-rate,
  - that the pre-existing predictions/trades/stats() path still works under WAL.

Runs standalone (`python3 tests/test_journal_signals.py`) AND under pytest. Uses a temp DB FILE
(so WAL is real, not the :memory: fallback), and cleans up its -wal/-shm sidecars.
"""
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root
from bot import journal  # noqa: E402


def _fresh_db():
    """A temp on-disk DB with the predictions/trades tables + the signals table ready."""
    d = tempfile.mkdtemp(prefix="sigtest_")
    path = os.path.join(d, "signals.db")
    con = journal.connect(path)
    journal.ensure_signals_table(con)
    return con, path, d


def _cleanup(con, path, d):
    con.close()
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass
    try:
        os.rmdir(d)
    except OSError:
        pass


def _pred(direction="SELL", conf=72, sl_usd=15.0, tp_usd=40.0, why="rejection at supply"):
    return dict(direction=direction, conf=conf, sl_usd=sl_usd, tp_usd=tp_usd, why=why)


def test_wal_pragma_is_set():
    con, path, d = _fresh_db()
    try:
        mode = con.execute("PRAGMA journal_mode").fetchone()[0]
        assert mode.lower() == "wal", mode  # real file -> real WAL (not :memory: fallback)
        busy = con.execute("PRAGMA busy_timeout").fetchone()[0]
        assert busy == 5000, busy
    finally:
        _cleanup(con, path, d)


def test_one_active_per_symbol_constraint():
    con, path, d = _fresh_db()
    try:
        sl, tp = 4115.0, 4060.0
        sid = journal.log_signal(con, _pred(), "XAUUSD.stp", 4100.0, sl, tp, ts=1000.0)
        assert sid > 0

        # A SECOND active insert for the SAME symbol must fail on the partial unique index.
        raised = False
        try:
            journal.log_signal(con, _pred(), "XAUUSD.stp", 4101.0, sl, tp, ts=1001.0)
        except sqlite3.IntegrityError:
            raised = True
        assert raised, "expected IntegrityError on 2nd active signal for same symbol"

        # A DIFFERENT symbol may be active concurrently.
        journal.log_signal(con, _pred(direction="BUY"), "EURUSD", 1.10, 1.09, 1.12, ts=1002.0)
        assert len(journal.load_active_signals(con)) == 2

        # After the XAUUSD signal resolves, the slot is released and it may fire again.
        journal.resolve_signal(con, sid, "WIN", tp, r_mult=2.5, reason="tp", ts=2000.0)
        sid2 = journal.log_signal(con, _pred(), "XAUUSD.stp", 4100.0, sl, tp, ts=3000.0)
        assert sid2 != sid
        actives = {r["symbol"] for r in journal.load_active_signals(con)}
        assert actives == {"XAUUSD.stp", "EURUSD"}, actives
    finally:
        _cleanup(con, path, d)


def test_full_lifecycle_log_then_resolve():
    con, path, d = _fresh_db()
    try:
        sl, tp = 4115.0, 4060.0
        sid = journal.log_signal(con, _pred(conf=72), "XAUUSD.stp", 4100.0, sl, tp,
                                 pred_id=7, ts=1000.0)
        active = journal.load_active_signals(con, "XAUUSD.stp")
        assert len(active) == 1
        row = active[0]
        assert row["id"] == sid and row["pred_id"] == 7
        assert row["direction"] == "SELL" and row["status"] == "active"
        assert row["entry"] == 4100.0 and row["sl"] == sl and row["tp"] == tp
        assert row["sl_usd"] == 15.0 and row["tp_usd"] == 40.0 and row["conf"] == 72
        assert row["setup_key"] == "XAUUSD.stp:SELL"          # default audit key (§4.7)
        assert row["horizon_sec"] == journal.DEFAULT_HORIZON_SEC
        assert row["last_session_price"] == 4100.0 and row["last_session_ts"] == 1000.0
        assert row["outcome"] is None and row["ts_resolved"] is None

        journal.resolve_signal(con, sid, "LOSS", sl, r_mult=-1.1, reason="sl", ts=2200.0)
        assert journal.load_active_signals(con, "XAUUSD.stp") == []   # slot released
        r = con.execute("SELECT status,outcome,exit_price,r_mult,reason,ts_resolved "
                        "FROM signals WHERE id=?", (sid,)).fetchone()
        assert r == ("resolved", "LOSS", sl, -1.1, "sl", 2200.0), r
    finally:
        _cleanup(con, path, d)


def _seed_scoreboard(con):
    """3 WIN, 4 LOSS, 3 EXPIRED = 10 resolved. Distinct symbols so the one-active index never
    blocks (each is resolved immediately). Returns the expected derived numbers."""
    # (outcome, r_mult, conf)
    fixtures = [
        ("WIN", 1.5, 65), ("WIN", 2.0, 72), ("WIN", 1.0, 85),
        ("LOSS", -1.1, 68), ("LOSS", -1.1, 75), ("LOSS", -1.1, 88), ("LOSS", -1.1, 61),
        ("EXPIRED", -0.2, 70), ("EXPIRED", 0.1, 80), ("EXPIRED", -0.3, 66),
    ]
    for i, (outcome, r, conf) in enumerate(fixtures):
        p = _pred(conf=conf)
        sid = journal.log_signal(con, p, f"SYM{i}", 100.0, 95.0, 110.0, ts=1000.0 + i)
        exit_px = 110.0 if outcome == "WIN" else (95.0 if outcome == "LOSS" else 101.0)
        journal.resolve_signal(con, sid, outcome, exit_px, r_mult=r, reason=outcome.lower(),
                               ts=2000.0 + i)


def test_signal_stats_math_with_expired():
    con, path, d = _fresh_db()
    try:
        # Empty-safe first.
        s0 = journal.signal_stats(con)
        assert s0["fired"] == 0 and s0["enough"] is False
        assert s0["all_in_expectancy_r"] is None and s0["win_rate_of_resolved"] is None
        assert s0["expired_r"] is None

        _seed_scoreboard(con)
        s = journal.signal_stats(con)

        # One consistent W/L/E count set, fired = WIN+LOSS+EXPIRED.
        assert (s["win"], s["loss"], s["expired"]) == (3, 4, 3), s
        assert s["fired"] == 10 and s["enough"] is True

        # PRIMARY: all-in mean-R over ALL fired = (4.5 - 4.4 - 0.4)/10 = -0.03 (EXPIRED counted).
        assert s["all_in_expectancy_r"] == -0.03, s["all_in_expectancy_r"]
        # SECONDARY: WIN/(WIN+LOSS) = 3/7 = 42.9%.
        assert s["win_rate_of_resolved"] == 42.9, s["win_rate_of_resolved"]
        # SEPARATE: EXPIRED mean-R = (-0.2 + 0.1 - 0.3)/3 = -0.133.
        assert s["expired_r"] == -0.133, s["expired_r"]

        # Confidence-bucketed hit-rate (win/(win+loss), EXPIRED excluded from denominator).
        by = s["by_conf"]
        assert by["60-69"] == {"win_pct": 33.3, "n": 3}, by["60-69"]   # 1W / 2L (conf 65,68,61)
        assert by["70-79"] == {"win_pct": 50.0, "n": 2}, by["70-79"]   # 1W / 1L (conf 72,75)
        assert by["80+"] == {"win_pct": 50.0, "n": 2}, by["80+"]       # 1W / 1L (conf 85,88)
    finally:
        _cleanup(con, path, d)


def test_min_resolved_gate():
    con, path, d = _fresh_db()
    try:
        # Below the min sample: PRIMARY + secondary read 'n/a' (None); EXPIRED-R is NOT gated.
        journal.resolve_signal(
            con, journal.log_signal(con, _pred(), "A", 100, 95, 110, ts=1.0),
            "WIN", 110, r_mult=2.0, reason="tp", ts=2.0)
        journal.resolve_signal(
            con, journal.log_signal(con, _pred(), "B", 100, 95, 110, ts=3.0),
            "EXPIRED", 101, r_mult=-0.5, reason="horizon", ts=4.0)

        s = journal.signal_stats(con)  # 2 resolved < default MIN_RESOLVED_FOR_RATES (10)
        assert s["enough"] is False
        assert s["all_in_expectancy_r"] is None
        assert s["win_rate_of_resolved"] is None
        assert s["expired_r"] == -0.5      # separate line still shown
        assert s["fired"] == 2 and s["win"] == 1 and s["expired"] == 1

        # Lowering the threshold makes the same sample 'enough'.
        s2 = journal.signal_stats(con, min_resolved=2)
        assert s2["enough"] is True
        assert s2["all_in_expectancy_r"] == 0.75          # (2.0 - 0.5)/2
        assert s2["win_rate_of_resolved"] == 100.0        # 1 win, 0 loss
    finally:
        _cleanup(con, path, d)


def test_existing_predictions_and_trades_still_work():
    """The pre-existing demo-bot path (predictions/trades/stats) must be untouched under WAL."""
    con, path, d = _fresh_db()
    try:
        pid = journal.log_prediction(con, "BUY", 62, 5, 10, "test", ts=1.0)
        journal.open_trade(con, pid, "XAUUSD.stp", "BUY", 0.01, 4000, 3995, 4010, ticket=111, ts=1.0)
        journal.close_trade(con, 111, 4010, +10.0, ts=2.0)
        journal.open_trade(con, pid, "XAUUSD.stp", "SELL", 0.01, 4010, 4015, 4000, ticket=112, ts=3.0)
        journal.close_trade(con, 112, 4015, -5.0, ts=4.0)
        s = journal.stats(con)
        assert s["closed_trades"] == 2 and s["win_rate"] == 50.0 and s["total_pnl"] == 5.0
        assert s["equity_curve"][-1]["equity"] == 5.0
    finally:
        _cleanup(con, path, d)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"OK  {fn.__name__}")
    print(f"\nall {len(fns)} signals-lifecycle self-checks passed")
