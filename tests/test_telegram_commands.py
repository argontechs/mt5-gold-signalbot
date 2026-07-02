"""Telegram command replies: pure handlers, chat-id auth, staleness, first-poll drain."""
import time

from bot import journal, telegram_commands as tc


def _con():
    con = journal.connect(":memory:")
    journal.ensure_kb_tables(con)
    return con


def _ctx(con):
    return {"con": con, "login": 30157,
            "equity": lambda: 500.25, "floating": lambda: -3.5,
            "open_positions": lambda: 1, "realized_today": lambda: -12.0}


def test_status_stats_and_help():
    con = _con()
    journal.set_state(con, "last_decision", "gate:conf<60")
    s = tc.handle_command("/status", _ctx(con))
    assert "500.25" in s and "-12.00" in s and "gate:conf<60" in s and "kill_flag: 0" in s
    journal.open_trade(con, 1, "X", "BUY", 0.03, 1, 1, 1, ticket=1, ts=1.0, account_login=30157)
    journal.close_trade(con, 1, 1.0, +9.0, ts=2.0)
    assert "1 closed" in tc.handle_command("/stats", _ctx(con))
    assert "/pause" in tc.handle_command("/help", _ctx(con))


def test_pause_resume_roundtrip():
    con = _con()
    r = tc.handle_command("/pause fomc week", _ctx(con))
    assert "paused" in r and journal.get_state(con, "kill_flag") == "1"
    assert journal.get_state(con, "kill_reason") == "fomc week"
    r = tc.handle_command("/resume", _ctx(con))
    assert "resumed" in r and journal.get_state(con, "kill_flag") == "0"


def test_why_lessons_and_unknown_stay_silent():
    con = _con()
    assert "no predictions yet" in tc.handle_command("/why", _ctx(con))
    journal.log_prediction(con, "BUY", 72, 5, 10, "trend up", "snap", ts=1.0)
    assert "BUY" in tc.handle_command("/why", _ctx(con))
    assert "no lessons yet" in tc.handle_command("/lessons", _ctx(con))
    assert tc.handle_command("hello there", _ctx(con)) is None
    assert tc.handle_command("/nope", _ctx(con)) is None
    assert "conf72" in tc.handle_command("/why@ArgonSignalBot", _ctx(con))


def _update(uid, chat_id, text, date=None):
    return {"update_id": uid,
            "message": {"chat": {"id": chat_id}, "text": text,
                        "date": date if date is not None else time.time()}}


def test_process_auth_and_staleness(monkeypatch):
    con = _con()
    sent = []
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(tc, "send_telegram", sent.append)
    monkeypatch.setattr(tc, "poll_updates", lambda c: [
        _update(1, 999, "/pause hijack"),                       # wrong chat -> ignored
        _update(2, 42, "/pause old", date=time.time() - 999),   # stale -> ignored
        _update(3, 42, "/status"),                              # fresh + ours -> answered
    ])
    tc.process(con, _ctx(con))
    assert len(sent) == 1 and "LIVE status" in sent[0]
    assert journal.get_state(con, "kill_flag") is None          # neither /pause executed


def test_first_poll_drains_backlog_silently(monkeypatch):
    con = _con()
    monkeypatch.setattr(tc, "_api", lambda m, p, timeout=10: {
        "ok": True, "result": [_update(7, 42, "/resume")]})
    assert tc.poll_updates(con) == []                           # first poll: drained, not obeyed
    assert journal.get_state(con, tc.OFFSET_KEY) == "7"
    monkeypatch.setattr(tc, "_api", lambda m, p, timeout=10: (
        {"ok": True, "result": [_update(8, 42, "/status")]} if p.get("offset") == 8
        else {"ok": True, "result": []}))
    ups = tc.poll_updates(con)                                  # second poll asks from 8
    assert len(ups) == 1 and ups[0]["update_id"] == 8
    assert journal.get_state(con, tc.OFFSET_KEY) == "8"


def test_api_failure_is_silent(monkeypatch):
    con = _con()
    monkeypatch.setattr(tc, "_api", lambda m, p, timeout=10: None)
    assert tc.poll_updates(con) == []
