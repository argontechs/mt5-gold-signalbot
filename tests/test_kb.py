"""KB core: feature capture, R grading, row-level scoring, rolling hit-rate."""
import math

import pandas as pd

from bot import journal, kb


def _con():
    con = journal.connect(":memory:")
    journal.ensure_kb_tables(con)
    return con


def _df(rsi=60.0, adx=30.0, atr=5.0, ef=4002.0, es=4000.0, close=4001.0):
    return pd.DataFrame({"Close": [close], "High": [close + 1], "Low": [close - 1],
                         "ema_fast": [ef], "ema_slow": [es], "rsi": [rsi],
                         "atr": [atr], "adx": [adx]})


def test_features_from_last_row():
    ts = 1782982380.0                       # 2026-07-02 08:53 UTC (a Thursday)
    f = kb.features_from(_df(), spread_pts=38.0, now_ts=ts)
    assert f["rsi"] == 60.0 and f["adx"] == 30.0 and f["atr"] == 5.0
    assert f["ema_spread"] == 2.0 and f["price"] == 4001.0 and f["spread_pts"] == 38.0
    assert f["hour_utc"] == 8 and f["dow"] == 3


def test_capture_roundtrip():
    con = _con()
    f = kb.features_from(_df(), 38.0, 1782982380.0)
    kb.capture(con, pred_id=7, feats=f, kb_block="BLOCK", ts=1.0)
    row = con.execute("SELECT pred_id, rsi, kb_block FROM decision_context").fetchone()
    assert row == (7, 60.0, "BLOCK")


def test_grade_r():
    assert kb.grade_r(-15.0, sl_usd=5.0, lots=0.03) == -1.0     # 0.03 lot = $3/$1 move
    assert kb.grade_r(+30.0, sl_usd=5.0, lots=0.03) == 2.0
    assert kb.grade_r(10.0, sl_usd=0, lots=0.03) is None


def _seed_preds(con, n, hit_dirs):
    """n predictions at hourly refs; realized move is +1 next bar, so BUY hits, SELL misses."""
    bars = []
    for i in range(n + 2):
        bars.append({"ts": 1000.0 + i * 3600, "close": 100.0 + i})
    for i in range(n):
        journal.log_prediction(con, hit_dirs[i % len(hit_dirs)], 65, 5, 10, "t", "s",
                               ts=1000.0 + i * 3600, ref_price=100.0 + i,
                               ref_ts=1000.0 + i * 3600)
    return bars


def test_scored_rows_and_recent_hit_rate():
    con = _con()
    bars = _seed_preds(con, 30, ["BUY", "SELL"])   # alternating hit/miss (up-tape)
    rows = kb.scored_rows(con, bars, limit=200)
    assert len(rows) == 30 and rows[0]["ts"] > rows[-1]["ts"]   # newest first
    assert all(r["hit"] == (r["direction"] == "BUY") for r in rows)
    hr = kb.recent_hit_rate(con, bars, n=20)
    assert hr is not None and math.isclose(hr, 0.5)
    assert kb.recent_hit_rate(_con(), bars, n=20) is None       # empty journal -> None
