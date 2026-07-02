"""The live bot replaces the demo bot -> caller "live" gets the demo-side budget path."""
from bot.llm_budget import Budget

CLOCK = {"t": 1000.0}


def _budget(tmp_path):
    return Budget(path=str(tmp_path / "b.json"), window_cap=10, week_cap=1000,
                  signal_cap_per_day=100, demo_reserve_per_day=48,
                  dev_headroom_frac=0.1, now_fn=lambda: CLOCK["t"])


def test_live_uses_demo_window_cap(tmp_path):
    b = _budget(tmp_path)
    grants = sum(1 for _ in range(20) if b.acquire("live"))
    assert grants == b.demo_window_cap()      # same ceiling as the demo caller


def test_live_not_capped_by_signal_daily_cap(tmp_path):
    b = Budget(path=str(tmp_path / "b2.json"), window_cap=100, week_cap=1000,
               signal_cap_per_day=1, demo_reserve_per_day=10,
               dev_headroom_frac=0.0, now_fn=lambda: CLOCK["t"])
    assert b.acquire("live") and b.acquire("live")   # signal_cap_per_day=1 must NOT bind
