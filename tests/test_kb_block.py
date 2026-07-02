"""KB retrieval: similarity, aggregates, lessons versioning/distillation, prompt block."""
from bot import journal, kb


def _con():
    con = journal.connect(":memory:")
    journal.ensure_kb_tables(con)
    return con


def _seed(con, rows):
    """rows: (rsi, adx, direction, pnl_or_None, account). Creates pred+context(+trade)."""
    bars = [{"ts": 1000.0 + i * 3600, "close": 100.0 + i} for i in range(len(rows) + 2)]
    for i, (rsi, adx, direction, pnl, acct) in enumerate(rows):
        ts = 1000.0 + i * 3600
        pid = journal.log_prediction(con, direction, 65, 5, 10, "w", "s", ts=ts,
                                     ref_price=100.0 + i, ref_ts=ts)
        kb.capture(con, pid, {"rsi": rsi, "adx": adx, "atr": 5.0, "ema_spread": 1.0,
                              "hour_utc": 9, "dow": 2, "spread_pts": 38.0,
                              "price": 100.0 + i}, ts=ts)
        if pnl is not None:
            journal.open_trade(con, pid, "XAUUSD.stp", direction, 0.03, 100.0 + i,
                               95.0, 110.0, ticket=100 + i, ts=ts, account_login=acct)
            journal.close_trade(con, 100 + i, 100.0, pnl, ts=ts + 60)
    return bars


def test_similar_setups_orders_by_feature_distance():
    con = _con()
    _seed(con, [(90.0, 50.0, "BUY", -15.0, 30157),     # far outlier
                (60.0, 30.0, "BUY", +30.0, 30157),     # exact match -> nearest
                (61.0, 31.0, "SELL", -15.0, 109093085)])
    lines = kb.similar_setups(con, {"rsi": 60.0, "adx": 30.0, "atr": 5.0,
                                    "ema_spread": 1.0, "hour_utc": 9, "dow": 2,
                                    "spread_pts": 38.0, "price": 200.0}, k=2)
    assert len(lines) == 2
    assert "BUY" in lines[0] and "+2.0R" in lines[0] and "[live]" in lines[0]
    assert "SELL" in lines[1] and "-1.0R" in lines[1] and "[demo]" in lines[1]


def test_aggregates_mention_hit_rate_directions_and_expectancy():
    con = _con()
    bars = _seed(con, [(60, 30, "BUY", +30.0, 30157), (55, 25, "SELL", -15.0, 109093085)] * 12)
    text = "\n".join(kb.aggregates(con, bars))
    assert "last 20" in text and "BUY" in text and "SELL" in text
    assert "London" in text or "Asia" in text or "NY" in text
    assert "R" in text and "live" in text and "demo" in text


def test_lessons_versioning_and_should_distill():
    con = _con()
    assert kb.latest_lessons(con) is None
    assert not kb.should_distill(con)                    # 0 closed trades
    _seed(con, [(60, 30, "BUY", +30.0, 30157)] * 10)     # 10 closed
    assert kb.should_distill(con)
    kb.add_lessons(con, "v1 lessons", n_closed=10, ts=1.0)
    assert kb.latest_lessons(con) == "v1 lessons"
    assert not kb.should_distill(con)                    # 10 closed since v1: 0
    kb.add_lessons(con, "v2", n_closed=10, ts=2.0)
    assert kb.latest_lessons(con) == "v2"
    v = con.execute("SELECT version FROM lessons ORDER BY id").fetchall()
    assert v == [(1,), (2,)]


def test_distill_calls_cli_and_stores(monkeypatch):
    con = _con()
    _seed(con, [(60, 30, "BUY", -15.0, 30157)] * 3)
    seen = {}

    def fake_cli(prompt, timeout):
        seen["prompt"] = prompt
        return "- lesson: stop buying chop"

    out = kb.distill(con, run_cli=fake_cli)
    assert out and kb.latest_lessons(con) == "- lesson: stop buying chop"
    assert "journal" in seen["prompt"].lower() and "BUY" in seen["prompt"]
    assert kb.distill(con, run_cli=lambda p, t: "") is None      # empty CLI -> no row


def test_distill_skips_cli_when_journal_dump_is_empty():
    """Closed trades exist but decision_context was never captured for them (the real DB's
    shape today: closed demo trades, empty decision_context) — journal_dump() is then empty
    and distill must return None WITHOUT calling the LLM (would otherwise fabricate lessons
    from nothing)."""
    con = _con()
    pid = journal.log_prediction(con, "BUY", 65, 5, 10, "w", "s", ts=1.0,
                                 ref_price=100.0, ref_ts=1.0)
    journal.open_trade(con, pid, "XAUUSD.stp", "BUY", 0.03, 100.0, 95.0, 110.0,
                       ticket=1, ts=1.0, account_login=30157)
    journal.close_trade(con, 1, 110.0, +30.0, ts=2.0)
    assert kb.journal_dump(con) == ""             # no decision_context rows -> empty dump

    called = {"flag": False}

    def flag_cli(prompt, timeout):
        called["flag"] = True
        return "- should never be produced"

    assert kb.distill(con, run_cli=flag_cli) is None
    assert not called["flag"]
    assert kb.latest_lessons(con) is None


def test_kb_block_assembles_all_sections():
    con = _con()
    bars = _seed(con, [(60, 30, "BUY", +30.0, 30157)] * 25)
    kb.add_lessons(con, "- some lesson", n_closed=25, ts=1.0)
    feats = {"rsi": 60.0, "adx": 30.0, "atr": 5.0, "ema_spread": 1.0, "hour_utc": 9,
             "dow": 2, "spread_pts": 38.0, "price": 125.0}
    block = kb.kb_block(con, feats, bars)
    assert block.startswith("YOUR TRACK RECORD")
    assert "Similar past setups" in block and "some lesson" in block
    assert block.rstrip().endswith("History is context; judge the current setup on its own merits.")


def test_aggregates_counts_null_login_as_demo():
    """Verify that trades with account_login=NULL are bucketed as demo, not dropped."""
    con = _con()
    bars = [{"ts": 1000.0 + i * 3600, "close": 100.0 + i} for i in range(4)]

    # Create two trades: one with NULL account_login, one with 30157 (live)
    for i, acct in enumerate([None, 30157]):
        ts = 1000.0 + i * 3600
        pid = journal.log_prediction(con, "BUY", 65, 5, 10, "w", "s", ts=ts,
                                     ref_price=100.0 + i, ref_ts=ts)
        kb.capture(con, pid, {"rsi": 60.0, "adx": 30.0, "atr": 5.0, "ema_spread": 1.0,
                              "hour_utc": 9, "dow": 2, "spread_pts": 38.0,
                              "price": 100.0 + i}, ts=ts)
        journal.open_trade(con, pid, "XAUUSD.stp", "BUY", 0.03, 100.0 + i,
                           95.0, 110.0, ticket=100 + i, ts=ts, account_login=acct)
        journal.close_trade(con, 100 + i, 100.0, +30.0, ts=ts + 60)

    text = "\n".join(kb.aggregates(con, bars))
    # NULL login trade should be in demo bucket
    assert "demo closed trades: 1" in text
    # 30157 trade should be in live bucket
    assert "live closed trades: 1" in text
