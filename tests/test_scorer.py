"""Assert tests for the offline direction-accuracy scorer (Phase 6 — spec §6.1 / §8).

Covers:
  - journal migration: connect() adds ref_price/ref_ts to a pre-existing predictions table,
    guarded/idempotent, old rows get NULL (never a fabricated reference);
  - log_prediction back-compat: still works WITHOUT ref_price/ref_ts (stores NULL), and stores
    them when given;
  - the pure scorer math end-to-end: a fixture predictions DB (with ref_price/ref_ts) + a
    forward-H1-bar fixture -> expected overall hit-rate AND the 60-69 / 70-79 / 80+ buckets;
  - non-directional (FLAT), no-reference, and no-forward-tape rows are excluded from the
    hit-rate denominator and counted separately;
  - loading forward bars from a saved JSON fixture file (the dry-run path);
  - the existing journal self-tests still pass under the migrated schema.

Runs standalone (`python3 tests/test_scorer.py`) AND under pytest. Uses temp DB FILES so WAL
is real, and cleans up the -wal/-shm sidecars.
"""
import json
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root
from bot import journal              # noqa: E402
from bot import score_predictions as scorer  # noqa: E402


def _fresh_db():
    d = tempfile.mkdtemp(prefix="scoretest_")
    path = os.path.join(d, "signals.db")
    con = journal.connect(path)
    return con, path, d


def _cleanup(con, path, d, *extra):
    con.close()
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass
    for f in extra:
        try:
            os.remove(f)
        except OSError:
            pass
    try:
        os.rmdir(d)
    except OSError:
        pass


# Forward H1 bars shared by the scoring fixtures (open-time, close). ~1h spacing.
_BARS = [(0, 100.0), (3600, 102.0), (7200, 99.0), (10800, 103.0), (14400, 101.0)]

# (direction, conf, ref_price, ref_ts, expected: 'hit'|'miss'|'flat'|'unscored'|'no_ref')
# ref_ts sits inside a bar; the realized move is the NEXT bar's close minus ref_price.
_PREDS = [
    ("BUY",  65, 100.0, 100,   "hit"),    # -> 3600 close 102  +2 up   BUY  hit   (bucket 60-69)
    ("SELL", 68, 100.0, 200,   "miss"),   # -> 3600 close 102  +2 up   SELL miss  (bucket 60-69)
    ("SELL", 72, 102.0, 3700,  "hit"),    # -> 7200 close 99   -3 down SELL hit   (bucket 70-79)
    ("BUY",  75, 102.0, 3800,  "miss"),   # -> 7200 close 99   -3 down BUY  miss  (bucket 70-79)
    ("BUY",  85, 99.0,  7300,  "hit"),    # -> 10800 close 103 +4 up   BUY  hit   (bucket 80+)
    ("BUY",  90, 99.0,  7400,  "hit"),    # -> 10800 close 103 +4 up   BUY  hit   (bucket 80+)
    ("FLAT", 55, 100.0, 100,   "flat"),   # no directional claim -> excluded
    ("BUY",  70, 101.0, 20000, "unscored"),  # ref_ts past the last bar -> no forward tape
    ("BUY",  55, 100.0, 100,   "hit"),    # conf<60: counts in overall n, NOT in any bucket
]


def _seed_predictions(con):
    for direction, conf, ref_price, ref_ts, _exp in _PREDS:
        journal.log_prediction(con, direction, conf, 5.0, 10.0, "why", "snap",
                               ref_price=ref_price, ref_ts=ref_ts)
    # One OLD-style row logged WITHOUT a reference (pre-migration caller) -> no_ref.
    journal.log_prediction(con, "BUY", 80, 5.0, 10.0, "legacy no-ref")


def test_log_prediction_backcompat_without_ref():
    con, path, d = _fresh_db()
    try:
        # No ref_price/ref_ts supplied — must still insert and store NULLs (back-compat).
        pid = journal.log_prediction(con, "BUY", 62, 5, 10, "test")
        row = con.execute("SELECT ref_price, ref_ts FROM predictions WHERE id=?", (pid,)).fetchone()
        assert row == (None, None), row
        # When supplied, they are stored verbatim.
        pid2 = journal.log_prediction(con, "SELL", 70, 5, 10, ref_price=4100.0, ref_ts=123.0)
        row2 = con.execute("SELECT ref_price, ref_ts FROM predictions WHERE id=?", (pid2,)).fetchone()
        assert row2 == (4100.0, 123.0), row2
    finally:
        _cleanup(con, path, d)


def test_migration_adds_columns_to_old_db():
    """A predictions table created with the OLD schema gains ref_price/ref_ts on connect(),
    idempotently, without fabricating references for existing rows."""
    d = tempfile.mkdtemp(prefix="scoremig_")
    path = os.path.join(d, "old.db")
    # Simulate a pre-Phase-6 DB: predictions WITHOUT ref_price/ref_ts.
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE predictions (id INTEGER PRIMARY KEY, ts REAL, direction TEXT, "
                "conf REAL, sl_usd REAL, tp_usd REAL, reasoning TEXT, snapshot TEXT)")
    raw.execute("INSERT INTO predictions(ts,direction,conf,sl_usd,tp_usd) VALUES(1.0,'BUY',80,5,10)")
    raw.commit()
    raw.close()

    con = journal.connect(path)   # runs _migrate_predictions
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(predictions)").fetchall()}
        assert "ref_price" in cols and "ref_ts" in cols, cols
        # The pre-existing row keeps NULL references — unscoreable, not invented.
        assert con.execute("SELECT ref_price, ref_ts FROM predictions WHERE id=1").fetchone() == (None, None)
        # New inserts through the migrated table accept references.
        journal.log_prediction(con, "SELL", 72, 5, 10, ref_price=4200.0, ref_ts=9.0)
        assert con.execute("SELECT ref_price FROM predictions WHERE ref_ts=9.0").fetchone()[0] == 4200.0
        # Idempotent: re-connecting on the already-migrated file must not raise or duplicate cols.
        con2 = journal.connect(path)
        cols2 = [r[1] for r in con2.execute("PRAGMA table_info(predictions)").fetchall()]
        con2.close()
        assert cols2.count("ref_price") == 1 and cols2.count("ref_ts") == 1, cols2
    finally:
        _cleanup(con, path, d)


def _assert_expected_report(r):
    # Overall: A,B,C,D,E,F, and the conf<55 BUY are all directional + scoreable = 7; hits = 5.
    assert r["n"] == 7 and r["hits"] == 5, r
    assert r["hit_pct"] == 71.4, r["hit_pct"]           # 5/7 = 71.43 -> 71.4
    # Exclusions counted separately, never folded into the denominator.
    assert r["flat_preds"] == 1, r                      # the FLAT row
    assert r["unscored"] == 1, r                        # ref_ts past the last bar
    assert r["no_ref"] == 1, r                          # the legacy no-reference row
    # Buckets (conf<60 BUY and the unscored conf-70 row are NOT bucketed).
    assert r["by_conf"]["60-69"] == {"n": 2, "hits": 1, "hit_pct": 50.0}, r["by_conf"]
    assert r["by_conf"]["70-79"] == {"n": 2, "hits": 1, "hit_pct": 50.0}, r["by_conf"]
    assert r["by_conf"]["80+"] == {"n": 2, "hits": 2, "hit_pct": 100.0}, r["by_conf"]
    assert r["horizon_bars"] == 1, r


def test_scorer_end_to_end_from_db_and_bars():
    con, path, d = _fresh_db()
    try:
        _seed_predictions(con)
        preds = scorer.load_predictions(con)
        r = scorer.score_predictions(preds, _BARS)
        _assert_expected_report(r)
        # format_report renders without error and carries the small-sample disclaimer.
        text = scorer.format_report(r)
        assert "SMALL-SAMPLE ESTIMATE" in text and "52.8%" in text, text
        assert "71.4%" in text, text
    finally:
        _cleanup(con, path, d)


def test_scorer_reads_bars_from_json_fixture_file():
    """The dry-run path: forward bars loaded from a saved JSON file (dict- and list-shaped)."""
    con, path, d = _fresh_db()
    fixture = os.path.join(d, "forward_h1_bars.json")
    try:
        _seed_predictions(con)
        # dict-of-bars shape with MT5-style 'time' key, to prove both aliases load.
        with open(fixture, "w") as f:
            json.dump({"bars": [{"time": ts, "close": c} for ts, c in _BARS]}, f)
        bars = scorer.load_bars_fixture(fixture)
        r = scorer.score_predictions(scorer.load_predictions(con), bars)
        _assert_expected_report(r)
    finally:
        _cleanup(con, path, d, fixture)


def test_scorer_horizon_two_bars():
    """horizon_bars=2 measures to the close two H1 bars after the prediction."""
    # ref at ts=100 -> bars after: 3600(102), 7200(99). horizon=2 -> close 99, move -1 (down).
    preds = [{"direction": "SELL", "conf": 72, "ref_price": 100.0, "ref_ts": 100}]
    r = scorer.score_predictions(preds, _BARS, horizon_bars=2)
    assert r["n"] == 1 and r["hits"] == 1 and r["hit_pct"] == 100.0, r  # -1 down, SELL -> hit
    # A BUY on the same setup would be a miss (still net downward over 2 bars).
    preds2 = [{"direction": "BUY", "conf": 72, "ref_price": 100.0, "ref_ts": 100}]
    r2 = scorer.score_predictions(preds2, _BARS, horizon_bars=2)
    assert r2["n"] == 1 and r2["hits"] == 0 and r2["hit_pct"] == 0.0, r2


def test_scorer_flat_move_is_a_miss():
    """A directional call whose realized move is exactly 0 is honestly counted as a miss."""
    bars = [(0, 100.0), (3600, 100.0)]   # next close == ref_price -> move 0
    preds = [{"direction": "BUY", "conf": 90, "ref_price": 100.0, "ref_ts": 100}]
    r = scorer.score_predictions(preds, bars)
    assert r["n"] == 1 and r["hits"] == 0 and r["hit_pct"] == 0.0, r


def test_scorer_empty_is_safe():
    r = scorer.score_predictions([], _BARS)
    assert r["n"] == 0 and r["hits"] == 0 and r["hit_pct"] is None, r
    assert r["by_conf"]["80+"] == {"n": 0, "hits": 0, "hit_pct": None}, r["by_conf"]
    assert "n/a" in scorer.format_report(r)


def test_existing_journal_selftests_still_pass():
    """The journal's own predictions/trades/stats path must be untouched by the migration."""
    con, path, d = _fresh_db()
    try:
        pid = journal.log_prediction(con, "BUY", 62, 5, 10, "test", ts=1.0)
        journal.open_trade(con, pid, "XAUUSD.stp", "BUY", 0.01, 4000, 3995, 4010, ticket=111, ts=1.0)
        journal.close_trade(con, 111, 4010, +10.0, ts=2.0)
        s = journal.stats(con)
        assert s["closed_trades"] == 1 and s["total_pnl"] == 10.0, s
    finally:
        _cleanup(con, path, d)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"OK  {fn.__name__}")
    print(f"\nall {len(fns)} scorer self-checks passed")
