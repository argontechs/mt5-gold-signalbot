"""Live-loop guards and decision path — all with fakes, no MetaTrader5 needed."""
import pytest

from bot import journal, live_run


class FakeAcct:
    def __init__(self, login=30157, trade_mode=0, equity=390.0):
        self.login, self.trade_mode, self.equity = login, trade_mode, equity


class FakeTerm:
    trade_allowed = True


class FakeTick:
    ask, bid = 4001.0, 4000.62   # 38 pts on a 2-digit gold quote


class FakeInfo:
    digits, point, filling_mode = 2, 0.01, 3
    spread = 38


class FakeMT5:
    ACCOUNT_TRADE_MODE_DEMO = 4          # anything != real marker below
    ACCOUNT_TRADE_MODE_REAL = 0

    def __init__(self, acct=None, positions=()):
        self.acct = acct or FakeAcct()
        self._positions = list(positions)
        self.initialized_with = None

    def initialize(self, path=None):
        self.initialized_with = path
        return True

    def account_info(self):
        return self.acct

    def terminal_info(self):
        return FakeTerm()

    def symbol_info(self, sym):
        return FakeInfo()

    def symbol_info_tick(self, sym):
        return FakeTick()

    def symbol_select(self, sym, on):
        return True

    def positions_get(self, symbol=None):
        return list(self._positions)

    def symbols_get(self):
        return []


ENV_OK = {"LIVE_MT5_PATH": r"C:\Program Files\MetaTrader 5\terminal64.exe",
          "LIVE_EXPECTED_LOGIN": "30157", "LIVE_TRADING": "YES"}


def _con():
    con = journal.connect(":memory:")
    journal.ensure_kb_tables(con)
    return con


@pytest.mark.parametrize("env_break", [
    {"LIVE_MT5_PATH": ""}, {"LIVE_EXPECTED_LOGIN": ""}, {"LIVE_TRADING": "no"}])
def test_startup_refuses_bad_env(env_break):
    with pytest.raises(SystemExit):
        live_run.startup_checks(FakeMT5(), {**ENV_OK, **env_break})


def test_startup_refuses_wrong_login_or_demo_or_no_autotrading():
    with pytest.raises(SystemExit):
        live_run.startup_checks(FakeMT5(FakeAcct(login=109093085)), ENV_OK)
    with pytest.raises(SystemExit):
        live_run.startup_checks(FakeMT5(FakeAcct(trade_mode=4)), ENV_OK)
    m = FakeMT5()
    m.terminal_info = lambda: type("T", (), {"trade_allowed": False})()
    with pytest.raises(SystemExit):
        live_run.startup_checks(m, ENV_OK)


def test_startup_happy_path_returns_symbol():
    assert live_run.startup_checks(FakeMT5(), ENV_OK)   # resolve_symbol fallback = "XAUUSD"


def _decide(con, mt5, call, placed):
    import pandas as pd
    df = pd.DataFrame({"Close": [4001.0] * 30, "High": [4002.0] * 30, "Low": [4000.0] * 30,
                       "ema_fast": [4001.0] * 30, "ema_slow": [4000.0] * 30,
                       "rsi": [60.0] * 30, "atr": [5.0] * 30, "adx": [30.0] * 30},
                      index=pd.date_range("2026-07-02", periods=30, freq="h", tz="UTC"))
    return live_run.decide_and_trade(
        mt5, con, "XAUUSD.stp", df,
        budget=type("B", (), {"acquire": staticmethod(lambda caller: True)})(),
        send=lambda text: None, run_predict=lambda snap, kb_block="": call,
        place=lambda *a, **k: placed(*a, **k))


def test_gate_rejection_is_journaled_not_traded():
    con = _con()
    journal.set_state(con, "kill_flag", "1")
    calls = []
    tag = _decide(con, FakeMT5(), {"direction": "BUY", "conf": 90, "sl_usd": 5,
                                   "tp_usd": 10, "why": "x"}, lambda *a: calls.append(a))
    assert tag == "gate:kill_flag" and not calls
    assert con.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] == 1  # still logged


def test_happy_path_places_order_and_journals_live_login():
    con = _con()
    placed = []

    def fake_place(sym, direction, lots, sl_usd, tp_usd, magic):
        placed.append((sym, direction, lots, magic))
        return 555, 4001.0

    tag = _decide(con, FakeMT5(), {"direction": "BUY", "conf": 75, "sl_usd": 5.0,
                                   "tp_usd": 10.0, "why": "x"}, fake_place)
    assert tag == "traded"
    assert placed == [("XAUUSD.stp", "BUY", 0.03, 770427)]
    t = con.execute("SELECT ticket, account_login, lots FROM trades").fetchone()
    assert t == (555, 30157, 0.03)


def test_no_call_and_low_conf_do_not_trade():
    con = _con()
    assert _decide(con, FakeMT5(), None, lambda *a: 0) == "no_call"
    assert _decide(con, FakeMT5(), {"direction": "SELL", "conf": 40, "sl_usd": 5,
                                    "tp_usd": 10, "why": ""}, lambda *a: 0) == "gate:conf<60"


def test_kill_switch_sets_flag_on_low_equity():
    con = _con()
    sent = []
    live_run.check_kill_switch(FakeMT5(FakeAcct(equity=150.0)), con, send=sent.append)
    assert journal.get_state(con, "kill_flag") == "1"
    assert any("KILL" in s.upper() for s in sent)
    sent.clear()                                    # second breach: no re-alert spam
    live_run.check_kill_switch(FakeMT5(FakeAcct(equity=150.0)), con, send=sent.append)
    assert not sent


def test_realized_today_only_counts_todays_utc_closes():
    con = _con()
    journal.open_trade(con, 1, "X", "BUY", 0.03, 1, 1, 1, ticket=1, ts=0.0,
                       account_login=30157)
    journal.close_trade(con, 1, 1.0, -20.0, ts=86_400 * 100 + 10)     # "today"
    journal.open_trade(con, 2, "X", "BUY", 0.03, 1, 1, 1, ticket=2, ts=0.0,
                       account_login=30157)
    journal.close_trade(con, 2, 1.0, -99.0, ts=86_400 * 99)           # yesterday
    now = 86_400 * 100 + 3600
    assert live_run.realized_today(con, 30157, now) == -20.0
