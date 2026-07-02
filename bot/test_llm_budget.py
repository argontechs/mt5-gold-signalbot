"""Assert-based unit tests for the shared Claude budget (bot/llm_budget.py).

Stdlib only. Time is injected via a fake clock — no sleeping — so window ROLLOVER is
exercised deterministically. Run: `python3 bot/test_llm_budget.py`.
"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bot.llm_budget import Budget, DAY_SEC   # noqa: E402


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def _mk(tmp, clk, **kw):
    kw.setdefault("path", os.path.join(tmp, "budget.json"))
    kw.setdefault("now_fn", clk)
    return Budget(**kw)


def test_reserve_isolation():
    """Near the 5h cap the SIGNAL bot is denied while the DEMO bot is still granted.

    window_sec == DAY so demo_reserve_window == demo_reserve_per_day (3). With window_cap 10,
    zero dev headroom, and enormous week/daily caps, the only binding counter is the 5h window:
    signal ceiling = 10 - 0 - 3 = 7, demo ceiling = 10.
    """
    tmp = tempfile.mkdtemp()
    clk = Clock()
    b = _mk(tmp, clk, window_sec=DAY_SEC, window_cap=10, week_cap=10_000,
            signal_cap_per_day=10_000, demo_reserve_per_day=3, dev_headroom_frac=0.0)
    assert b.signal_window_cap() == 7
    assert b.demo_window_cap() == 10

    for i in range(7):
        assert b.acquire("signal") is True, f"signal {i} should be granted"
    # 8th signal is denied — it would eat into the demo reserve.
    assert b.acquire("signal") is False, "signal must be denied at its 7-slot share"
    assert b.acquire("signal") is False, "still denied on retry (no claw-back)"

    # ...but the demo bot is still served from the protected reserve (3 slots: 8,9,10).
    assert b.acquire("demo") is True, "demo #8 must be granted from its reserve"
    assert b.acquire("demo") is True, "demo #9 must be granted"
    assert b.acquire("demo") is True, "demo #10 fills the window"
    # Window now full (10/10) — even demo is denied, but signal was denied first (isolation).
    assert b.acquire("demo") is False, "demo denied only once the whole window is full"
    assert b.snapshot()["window"] == 10
    print("test_reserve_isolation OK")


def test_rolling_window_rollover():
    """Calls free capacity as the rolling window slides — injected clock, no sleeping."""
    tmp = tempfile.mkdtemp()
    clk = Clock(t=0.0)
    b = _mk(tmp, clk, window_sec=100.0, window_cap=3, week_cap=10_000,
            signal_cap_per_day=10_000, demo_reserve_per_day=0, dev_headroom_frac=0.0)
    assert b.signal_window_cap() == 3

    # Fill the 3-slot window at t=0.
    for i in range(3):
        assert b.acquire("signal") is True, i
    assert b.acquire("signal") is False, "window full at t=0"

    # Slide time so the first three calls (ts=0) fall OUTSIDE [t-100, t]. At t=101 the
    # window start is 1.0, so all ts=0 calls are excluded and capacity is restored.
    clk.t = 101.0
    assert b.snapshot()["window"] == 0, "old calls aged out of the 5h(=100s) window"
    for i in range(3):
        assert b.acquire("signal") is True, f"freed slot {i}"
    assert b.acquire("signal") is False, "window full again at t=101"

    # Partial slide: only some calls age out. Advance to t=150 (window start 50). The three
    # calls at t=101 are still inside -> still full; advance to t=201 -> all cleared.
    clk.t = 150.0
    assert b.snapshot()["window"] == 3
    assert b.acquire("signal") is False
    clk.t = 202.0
    assert b.snapshot()["window"] == 0
    assert b.acquire("signal") is True
    print("test_rolling_window_rollover OK")


def test_weekly_cap():
    """The weekly counter binds even when the 5h window has room, for BOTH callers."""
    tmp = tempfile.mkdtemp()
    clk = Clock(t=0.0)
    # Big window so it never binds; week_cap 4 is the only limit. week_sec kept default 7d.
    b = _mk(tmp, clk, window_sec=10.0, window_cap=10_000, week_cap=4,
            signal_cap_per_day=10_000, demo_reserve_per_day=0, dev_headroom_frac=0.0)
    # Spread calls an hour apart so the 5h/10s window never accumulates, only the week does.
    for i in range(4):
        clk.t = i * 3600.0
        assert b.acquire("signal") is True, i
    clk.t = 4 * 3600.0
    assert b.acquire("signal") is False, "weekly cap reached"
    assert b.acquire("demo") is False, "weekly cap is shared — demo denied too"
    # After a full week the earliest call ages out and one slot frees.
    clk.t = 7 * DAY_SEC + 1
    assert b.snapshot()["week"] == 3
    assert b.acquire("demo") is True
    print("test_weekly_cap OK")


def test_dev_headroom_never_consumed():
    """Neither bot may draw the dev-headroom slots reserved for interactive Claude Code."""
    tmp = tempfile.mkdtemp()
    clk = Clock()
    # window_cap 10, headroom 20% -> 2 slots. demo_reserve 0. Both bots capped at 8.
    b = _mk(tmp, clk, window_sec=DAY_SEC, window_cap=10, week_cap=10_000,
            signal_cap_per_day=10_000, demo_reserve_per_day=0, dev_headroom_frac=0.2)
    assert b.dev_headroom == 2
    assert b.demo_window_cap() == 8 and b.signal_window_cap() == 8
    for i in range(8):
        assert b.acquire("demo") is True, i
    assert b.acquire("demo") is False, "the last 2 slots are dev headroom"
    assert b.acquire("signal") is False, "signal cannot take dev headroom either"
    assert b.snapshot()["window"] == 8
    print("test_dev_headroom_never_consumed OK")


def test_signal_daily_cap():
    """The 150/day-style signal cap binds on signal calls independent of the 5h window."""
    tmp = tempfile.mkdtemp()
    clk = Clock(t=0.0)
    b = _mk(tmp, clk, window_sec=1.0, window_cap=10_000, week_cap=10_000,
            signal_cap_per_day=3, demo_reserve_per_day=0, dev_headroom_frac=0.0)
    for i in range(3):
        clk.t = i          # 1s apart so the tiny 5h(=1s) window never binds
        assert b.acquire("signal") is True, i
    clk.t = 3
    assert b.acquire("signal") is False, "signal daily cap reached"
    assert b.acquire("demo") is True, "demo has no per-day signal cap"
    # A day later the signal calls age out of the 24h counter.
    clk.t = DAY_SEC + 4
    assert b.acquire("signal") is True
    print("test_signal_daily_cap OK")


_CHILD = r"""
import os, sys
sys.path.insert(0, {root!r})
from bot.llm_budget import Budget
b = Budget(path={path!r}, window_sec=1e12, window_cap=10_000_000,
           week_sec=1e12, week_cap=10_000_000, signal_cap_per_day=10_000_000,
           demo_reserve_per_day=0, dev_headroom_frac=0.0)
g = sum(1 for _ in range({n}) if b.acquire("signal"))
print(g)
"""


def test_cross_process_mutual_exclusion():
    """Concurrent processes share the flock/msvcrt lock: no lost updates under contention.

    Each of P processes grants N calls against caps far above P*N. The recorded total must
    equal P*N exactly — a dropped update from a race would make it smaller.
    """
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, "budget.json")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    procs, per = 5, 40
    src = _CHILD.format(root=root, path=path, n=per)
    running = [subprocess.Popen([sys.executable, "-c", src],
                                stdout=subprocess.PIPE, text=True) for _ in range(procs)]
    granted = sum(int(p.communicate()[0].strip()) for p in running)
    assert granted == procs * per, granted
    b = Budget(path=path, window_sec=1e12, window_cap=10_000_000, week_sec=1e12,
               week_cap=10_000_000)
    assert b.snapshot()["window"] == procs * per, "lost update under lock contention"
    print("test_cross_process_mutual_exclusion OK")


if __name__ == "__main__":
    test_reserve_isolation()
    test_rolling_window_rollover()
    test_weekly_cap()
    test_dev_headroom_never_consumed()
    test_signal_daily_cap()
    test_cross_process_mutual_exclusion()
    print("\nALL llm_budget tests passed.")
