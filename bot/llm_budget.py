"""Shared Claude token budget — the one gate BOTH bots must pass before `claude -p`.

The only resource the demo bot (`bot/run.py`) and the signal bot share is the single
Claude subscription. This module is a **cross-process, file-locked token bucket** that both
`claude -p` callers acquire before invoking the CLI. It has no third-party deps (stdlib only)
and no dependency on the demo bot being importable.

Concrete accounting (resolves review-#2 MEDIUM "budget accounting hand-wavy").
================================================================================
State is a small JSON file — a list of recent call records ``{"ts": epoch, "caller": ...}`` —
guarded by a co-located lock file. Every `acquire()` prunes records older than the weekly
window, then keys the grant/deny decision on THREE explicit rolling counters:

  1. **5h rolling window** (``window_sec``, default 5h) — total automated calls, BOTH bots.
     This is the primary Claude-plan constraint. Two reserves are carved out of it:
       - **dev headroom** = ``ceil(window_cap * dev_headroom_frac)`` slots, never drawn by
         either bot (keeps the user's own Claude Code sessions working);
       - **demo reserve** = the per-day demo reserve expressed against the 5h window,
         ``ceil(demo_reserve_per_day * window_sec / 86400)`` slots, drawable ONLY by demo.
     So the signal bot's 5h ceiling is ``window_cap - headroom - demo_reserve`` while demo's
     is ``window_cap - headroom``. Between those two lies a band of ``demo_reserve`` slots in
     which the SIGNAL bot is denied but the DEMO bot is still granted — the signal bot is cut
     off BEFORE it can starve the demo bot's hourly call. (reserve isolation)
  2. **Weekly cap** (``week_sec``, default 7d) — total automated calls, BOTH bots. Hard ceiling.
  3. **Signal daily cap** (rolling 24h) — the 150/day signal draw, keyed on signal calls only.

Mapping of the spec's per-day figures onto the counters `acquire()` actually keys on:
  - ``SIGNAL_LLM_CAP_PER_DAY`` (150) -> rolling-24h counter over signal calls (counter #3).
  - ``DEMO_RESERVE_PER_DAY`` (30)  -> a rolling-5h reserve of ceil(30 * 5/24) = 7 slots that
    signal may not touch (subtracted from counter #1 for signal, not for demo).
  - ``DEV_HEADROOM_FRAC`` (0.15)   -> ceil(15% of window_cap) slots subtracted for BOTH bots.

Denials return ``False`` and record NOTHING (no claw-back). The signal bot treats a denial as
a spent slot (advances ``last_eval_ts``) so it waits a full ``EVAL_SEC`` before retrying and
never claws at freed quota (§4.1). Every denial logs which counter tripped it.

Cross-platform lock: ``fcntl.flock`` on POSIX, ``msvcrt.locking`` on Windows, selected by
``os.name``. (POSIX flock is the conceptual model; Windows uses msvcrt, per §4.1.)
"""
import json
import logging
import math
import os
import time
from contextlib import contextmanager

log = logging.getLogger("llm_budget")

DAY_SEC = 86400.0

# ---- Max-tier defaults (all overridable via env; "tune to actual limits", §4.1) -------------
DEF_BUDGET_PATH = os.environ.get("CLAUDE_BUDGET_PATH", r"C:\MT5-Shared\claude_budget.json")
DEF_WINDOW_SEC = float(os.environ.get("CLAUDE_WINDOW_SEC", 5 * 3600))      # rolling 5h window
DEF_WINDOW_CAP = int(os.environ.get("CLAUDE_WINDOW_CAP", 50))              # calls / 5h, both bots
DEF_WEEK_SEC = float(os.environ.get("CLAUDE_WEEK_SEC", 7 * DAY_SEC))       # rolling 7d window
DEF_WEEK_CAP = int(os.environ.get("CLAUDE_WEEK_CAP", 1400))               # calls / week, both bots
DEF_SIGNAL_CAP_PER_DAY = int(os.environ.get("CLAUDE_SIGNAL_CAP", 150))     # signal draw / 24h
DEF_DEMO_RESERVE_PER_DAY = int(os.environ.get("CLAUDE_DEMO_RESERVE", 30))  # demo-only slice / 24h
DEF_DEV_HEADROOM_FRAC = float(os.environ.get("CLAUDE_DEV_HEADROOM", 0.15))  # never-drawn fraction


# ---- cross-platform inter-process file lock -------------------------------------------------
if os.name == "nt":
    import msvcrt

    def _lock_fd(fd):
        fd.seek(0)
        msvcrt.locking(fd.fileno(), msvcrt.LK_LOCK, 1)   # blocks/retries ~10s then raises

    def _unlock_fd(fd):
        fd.seek(0)
        msvcrt.locking(fd.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock_fd(fd):
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX)

    def _unlock_fd(fd):
        fcntl.flock(fd.fileno(), fcntl.LOCK_UN)


@contextmanager
def budget_lock(lock_path):
    """`with budget_lock(path):` — exclusive cross-process lock on a co-located lock file."""
    os.makedirs(os.path.dirname(os.path.abspath(lock_path)) or ".", exist_ok=True)
    # Open r+ if present else create with one byte (msvcrt needs a byte to lock).
    if not os.path.exists(lock_path):
        with open(lock_path, "wb") as f:
            f.write(b".")
    fd = open(lock_path, "r+b")
    try:
        _lock_fd(fd)
        try:
            yield
        finally:
            _unlock_fd(fd)
    finally:
        fd.close()


class Budget:
    """A file-locked shared token bucket. Construct once per process; call `acquire()` per look.

    `now_fn` is injectable so tests can slide the rolling window without sleeping.
    """

    def __init__(self, path=DEF_BUDGET_PATH, lock_path=None,
                 window_sec=DEF_WINDOW_SEC, window_cap=DEF_WINDOW_CAP,
                 week_sec=DEF_WEEK_SEC, week_cap=DEF_WEEK_CAP,
                 signal_cap_per_day=DEF_SIGNAL_CAP_PER_DAY,
                 demo_reserve_per_day=DEF_DEMO_RESERVE_PER_DAY,
                 dev_headroom_frac=DEF_DEV_HEADROOM_FRAC,
                 now_fn=time.time):
        self.path = path
        self.lock_path = lock_path or (path + ".lock")
        self.window_sec = float(window_sec)
        self.window_cap = int(window_cap)
        self.week_sec = float(week_sec)
        self.week_cap = int(week_cap)
        self.signal_cap_per_day = int(signal_cap_per_day)
        self.demo_reserve_per_day = int(demo_reserve_per_day)
        self.dev_headroom_frac = float(dev_headroom_frac)
        self._now = now_fn

    # -- derived reserve/headroom sizes (in 5h-window slots) --
    @property
    def dev_headroom(self):
        return math.ceil(self.window_cap * self.dev_headroom_frac)

    @property
    def demo_reserve_window(self):
        """The per-day demo reserve expressed against the rolling 5h window."""
        return math.ceil(self.demo_reserve_per_day * self.window_sec / DAY_SEC)

    def signal_window_cap(self):
        """Max signal calls per 5h window: below the demo reserve and dev headroom."""
        return self.window_cap - self.dev_headroom - self.demo_reserve_window

    def demo_window_cap(self):
        """Max demo calls per 5h window: below the dev headroom (may draw the demo reserve)."""
        return self.window_cap - self.dev_headroom

    # -- state io (always called under the lock) --
    def _read(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            calls = data.get("calls", [])
            if isinstance(calls, list):
                return [c for c in calls if isinstance(c, dict) and "ts" in c]
        except (FileNotFoundError, ValueError, OSError):
            pass
        return []

    def _write(self, calls):
        tmp = self.path + ".tmp"
        os.makedirs(os.path.dirname(os.path.abspath(self.path)) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"calls": calls}, f)
        os.replace(tmp, self.path)   # atomic

    def _counts(self, calls, now):
        """(n_window, n_week, n_day_signal) after pruning to the weekly window."""
        week_start = now - self.week_sec
        window_start = now - self.window_sec
        day_start = now - DAY_SEC
        calls = [c for c in calls if c["ts"] >= week_start]       # prune stale
        n_week = len(calls)
        n_window = sum(1 for c in calls if c["ts"] >= window_start)
        n_day_signal = sum(1 for c in calls
                           if c["ts"] >= day_start and c.get("caller") == "signal")
        return calls, n_window, n_week, n_day_signal

    def acquire(self, caller, priority="normal"):
        """Try to spend one Claude call slot for `caller` ("demo" | "signal").

        Returns True (slot recorded) or False (denied — nothing recorded, no claw-back).
        `priority` is accepted for API compatibility; the reserve is keyed on `caller`.
        """
        demo = (caller in ("demo", "live"))   # the live bot replaced the demo bot (spec §2)
        with budget_lock(self.lock_path):
            now = self._now()
            calls, n_window, n_week, n_day_signal = self._counts(self._read(), now)

            # 2) weekly cap — shared hard ceiling, both bots.
            if n_week + 1 > self.week_cap:
                log.warning("budget DENY %s: weekly cap (%d/%d in last %.0fh)",
                            caller, n_week, self.week_cap, self.week_sec / 3600)
                return False

            if demo:
                # 1) 5h window — demo may use its reserve; only dev headroom is protected.
                if n_window + 1 > self.demo_window_cap():
                    log.warning("budget DENY demo: 5h-window (%d/%d, dev-headroom %d protected)",
                                n_window, self.demo_window_cap(), self.dev_headroom)
                    return False
            else:
                # 1) 5h window — signal is cut off leaving the demo reserve + dev headroom.
                if n_window + 1 > self.signal_window_cap():
                    log.warning("budget DENY signal: 5h-window (%d/%d; demo-reserve %d + "
                                "dev-headroom %d protected)", n_window, self.signal_window_cap(),
                                self.demo_reserve_window, self.dev_headroom)
                    return False
                # 3) signal daily cap — rolling 24h, signal calls only.
                if n_day_signal + 1 > self.signal_cap_per_day:
                    log.warning("budget DENY signal: daily cap (%d/%d in last 24h)",
                                n_day_signal, self.signal_cap_per_day)
                    return False

            calls.append({"ts": now, "caller": caller})
            self._write(calls)
            log.debug("budget GRANT %s: window %d, week %d, signal/day %d",
                      caller, n_window + 1, n_week + 1,
                      n_day_signal + (0 if demo else 1))
            return True

    def snapshot(self):
        """Current usage against each counter — for startup/heartbeat logging (read-only)."""
        with budget_lock(self.lock_path):
            now = self._now()
            _, n_window, n_week, n_day_signal = self._counts(self._read(), now)
        return {"window": n_window, "week": n_week, "signal_day": n_day_signal}

    def describe(self):
        """One-line resolved-caps + current-usage summary for startup logs (§4.1)."""
        s = self.snapshot()
        return (f"claude budget: 5h-window cap {self.window_cap} "
                f"(signal<= {self.signal_window_cap()}, demo<= {self.demo_window_cap()}, "
                f"demo-reserve {self.demo_reserve_window}, dev-headroom {self.dev_headroom}); "
                f"weekly cap {self.week_cap}; signal/day {self.signal_cap_per_day}; "
                f"usage window={s['window']} week={s['week']} signal_day={s['signal_day']}")


# ---- module-level convenience (a process-wide default bucket from env) ----------------------
_default = None


def default_budget():
    """Lazily build the process-wide bucket from env defaults."""
    global _default
    if _default is None:
        _default = Budget()
    return _default


def acquire(caller, priority="normal"):
    """`budget.acquire(...)` convenience against the env-configured default bucket."""
    return default_budget().acquire(caller, priority)


if __name__ == "__main__":  # offline decision-math self-check (no sleeping, injected clock)
    import tempfile
    logging.basicConfig(level=logging.INFO)
    clk = {"t": 1000.0}
    d = tempfile.mkdtemp()
    # window_sec == DAY so demo_reserve_window == demo_reserve_per_day for easy arithmetic.
    b = Budget(path=os.path.join(d, "b.json"), window_sec=DAY_SEC, window_cap=10,
               week_cap=10_000, signal_cap_per_day=10_000, demo_reserve_per_day=3,
               dev_headroom_frac=0.0, now_fn=lambda: clk["t"])
    assert b.signal_window_cap() == 7 and b.demo_window_cap() == 10, b.describe()
    for i in range(7):
        assert b.acquire("signal") is True, i
    assert b.acquire("signal") is False          # signal cut off at its 7-slot share
    assert b.acquire("demo") is True             # demo still granted from its reserve
    print("llm_budget self-check OK —", b.describe())
