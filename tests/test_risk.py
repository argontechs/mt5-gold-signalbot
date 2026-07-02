"""Deterministic pre-trade gates — the primary safety system of the live bot."""
import pytest

from bot import risk

GOOD_CALL = {"direction": "BUY", "conf": 65.0, "sl_usd": 5.0, "tp_usd": 10.0, "why": "x"}


def _gates(**over):
    base = dict(kill_flag=False, equity=390.0, realized_today=0.0, floating=0.0,
                open_positions=0, spread_pts=38.0, call=dict(GOOD_CALL), conf_min=60,
                hour_utc=10)
    base.update(over)
    return risk.check_gates(**base)


def test_happy_path_passes():
    assert _gates() == (True, "ok")


@pytest.mark.parametrize("over,reason", [
    (dict(kill_flag=True), "kill_flag"),
    (dict(equity=199.99), "equity_floor"),
    (dict(realized_today=-50.0), "daily_cap"),
    (dict(realized_today=-30.0, floating=-25.0), "daily_cap"),   # floating counts
    (dict(open_positions=1), "max_positions"),
    (dict(spread_pts=49.0), "spread"),
    (dict(hour_utc=21), "rollover"),
    (dict(hour_utc=22), "rollover"),
    (dict(call=None), "no_call"),
    (dict(call={**GOOD_CALL, "direction": "NONE"}), "no_call"),
    (dict(call={**GOOD_CALL, "conf": 59.0}), "conf<60"),
    (dict(call={**GOOD_CALL, "sl_usd": 3.9}), "sl_bounds"),
    (dict(call={**GOOD_CALL, "sl_usd": 21.0}), "sl_bounds"),
    (dict(call={**GOOD_CALL, "tp_usd": 1.0}), "tp_bounds"),
    (dict(call={**GOOD_CALL, "tp_usd": 41.0}), "tp_bounds"),
    (dict(call={**GOOD_CALL, "sl_usd": 6.0, "tp_usd": 8.9}), "rr<1.5"),
])
def test_each_gate_rejects(over, reason):
    ok, r = _gates(**over)
    assert not ok and r == reason


def test_gate_order_kill_flag_first():
    ok, r = _gates(kill_flag=True, equity=0.0, open_positions=3)
    assert r == "kill_flag"          # first gate wins — deterministic ordering


def test_boundaries_are_inclusive():
    assert _gates(equity=200.0)[0]                              # floor is >=
    assert _gates(realized_today=-49.99)[0]                     # cap is strict <= -50
    assert not _gates(realized_today=-50.0)[0]
    assert _gates(spread_pts=48.0)[0]                           # spread <= 48 ok
    assert _gates(hour_utc=20)[0] and _gates(hour_utc=23)[0]    # blackout is 21-22 only
    assert _gates(call={**GOOD_CALL, "sl_usd": 4.0, "tp_usd": 40.0})[0]
    assert _gates(call={**GOOD_CALL, "sl_usd": 6.0, "tp_usd": 9.0})[0]   # rr exactly 1.5 ok


def test_bucket_gate_rejects_with_label():
    ok, r = _gates(bad_bucket="Asia:BUY")
    assert not ok and r == "bucket:Asia:BUY"
    assert _gates(bad_bucket=None) == (True, "ok")


def test_blocked_bucket_preregistered_thresholds():
    stats = {("BUY", "Asia"): (6, 20)}                       # 30% over 20 -> block
    assert risk.blocked_bucket("BUY", "Asia", stats)
    assert not risk.blocked_bucket("SELL", "Asia", stats)    # no data -> never block
    assert not risk.blocked_bucket("BUY", "London", stats)
    assert not risk.blocked_bucket("BUY", "Asia", {("BUY", "Asia"): (6, 19)})   # n<20
    assert not risk.blocked_bucket("BUY", "Asia", {("BUY", "Asia"): (7, 20)})   # 35% not <35%


def test_dynamic_conf_min_ladder_and_hysteresis():
    assert risk.dynamic_conf_min(None) == 60          # not enough data -> base
    assert risk.dynamic_conf_min(0.39) == 75
    assert risk.dynamic_conf_min(0.44) == 70
    assert risk.dynamic_conf_min(0.50) == 60
    assert risk.dynamic_conf_min(0.47, prev=70) == 70  # hysteresis band holds prev
    assert risk.dynamic_conf_min(0.47, prev=75) == 75
    assert risk.dynamic_conf_min(0.47, prev=60) == 60
