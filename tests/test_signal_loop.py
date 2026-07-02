"""Phase-5 DRY-RUN gate for the continuous state machine (spec §4/§5) — no MT5, no network.

Everything MT5/LLM/network-facing is dependency-injected into SignalBot, so the whole
HUNTING → ACTIVE → COOLDOWN lifecycle runs against a FAKE mt5, a STUBBED predict (a plain
callable, no `claude` process), a STUB pusher, an in-memory clock, and a temp signals.db.

Asserts the behavioural invariants the honesty/cost design rests on:
  * HUNTING → fresh confident signal → ACTIVE → price hits TP → resolves → COOLDOWN;
  * fires EXACTLY ONCE per setup (a same-direction call while ACTIVE stays quiet);
  * predict() is invoked ONLY while HUNTING and ZERO times while ACTIVE (the shared-budget bound);
  * after a simulated restart, rehydrate does NOT re-fire (or orphan) the still-open setup;
  * the snapshot PUSH happens every tick, even while a (simulated slow) predict is in flight
    (predict runs off the critical path — review-#2 MED / §4.9).

Runs standalone (`python3 tests/test_signal_loop.py`) AND under pytest.
"""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root
from bot import journal            # noqa: E402
from bot import signalbot as sb    # noqa: E402

SYM = "XAUUSD.stp"


# --------------------------------------------------------------------------- temp DB
def _fresh_db():
    import tempfile
    d = tempfile.mkdtemp(prefix="sigloop_")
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


# --------------------------------------------------------------------------- fakes
class FakeTick:
    def __init__(self, t, bid, ask):
        self.time, self.bid, self.ask = t, bid, ask


class FakeMT5:
    """Only symbol_info_tick is needed (market_open reads .time; spread reads bid/ask). tick.time
    ADVANCES every read so signal_core.market_open() stays OPEN (offset-agnostic liveness)."""
    def __init__(self):
        self._clock = 1000

    def symbol_info_tick(self, sym):
        self._clock += 1
        return FakeTick(self._clock, 3999.90, 4000.10)   # spread 0.20


class PredictStub:
    """A plain callable standing in for guarded_predict — NO claude process. Counts calls so the
    test can prove predict is invoked only while HUNTING and never while ACTIVE. Optionally blocks
    on an Event to simulate a slow/in-flight predict."""
    def __init__(self, result, block=None):
        self.result = result
        self.block = block
        self.calls = 0

    def __call__(self, snap):
        self.calls += 1
        if self.block is not None:
            self.block.wait(5.0)
        if isinstance(self.result, BaseException):
            raise self.result
        return dict(self.result)


class BudgetStub:
    def __init__(self, grant=True):
        self.grant = grant
        self.calls = 0

    def acquire(self, caller, priority="normal"):
        self.calls += 1
        return self.grant


class Harness:
    """Holds the mutable tape state, counters and clock the test drives between cycles."""
    def __init__(self):
        self.tape = {"bar": 0, "price": 4000.0, "atr": 10.0, "high": 4001.0, "low": 3999.0}
        self.pushes = []
        self.sent = []
        self.clock = {"t": 10_000.0}

    def now(self):
        return self.clock["t"]

    def tick_clock(self, dt=60.0):
        self.clock["t"] += dt

    def read_tape(self, sym):
        t = self.tape
        if t is None:
            return None
        return sb._Tape(t["bar"], t["price"], t["atr"], "snap-text",
                        [(t["bar"], t["high"], t["low"])])

    def push_fn(self, snap, url, token):
        self.pushes.append(snap)
        return True

    def snapshot_fn(self, mt5, offset):
        return {"schema": 1, "account": {"login": 1}}

    def send_fn(self, text):
        self.sent.append(text)


def _make_bot(con, h, stub, budget, eval_sec=0.0):
    return sb.SignalBot(
        FakeMT5(), con, [SYM],
        read_tape=h.read_tape, predict_fn=stub, snapshot_fn=h.snapshot_fn,
        push_fn=h.push_fn, send_fn=h.send_fn, budget=budget, now_fn=h.now,
        push_url="https://x/ingest", push_token="tok", read_only_confirmed=True,
        # tunables tuned for a deterministic dry run:
        eval_sec=eval_sec, material_atr_frac=0.0, cooldown_sec=1e9, push_interval=0.0,
        conf_min=60, min_sl_atr_frac=0.5, fresh_atr_frac=0.5, horizon_sec=86400.0,
        commission_usd=0.0, stale_polls=3,
    )


_FRESH_BUY = dict(direction="BUY", conf=72, sl_usd=8.0, tp_usd=16.0, why="reclaimed EMA, trend up")


# --------------------------------------------------------------------------- the lifecycle
def test_hunting_to_active_to_tp_to_cooldown_fires_once():
    con, path, d = _fresh_db()
    try:
        h = Harness()
        stub = PredictStub(_FRESH_BUY)
        budget = BudgetStub(grant=True)
        bot = _make_bot(con, h, stub, budget)

        # --- Cycle 1: HUNTING → dispatch predict to a background thread (not yet consumed) ---
        bot.cycle()
        assert bot.state[SYM]["state"] == "HUNTING", bot.state[SYM]["state"]
        assert bot.state[SYM]["pending"] is not None            # in flight
        assert stub.calls == 1                                  # dispatched exactly once
        assert len(h.pushes) == 1                               # push happened this tick
        assert len(h.sent) == 0                                 # nothing fired yet

        bot.wait_for_pending()                                  # let the bg predict finish
        h.tick_clock()

        # --- Cycle 2: consume the result → FRESH confident BUY → FIRE → ACTIVE ---
        bot.cycle()
        assert bot.state[SYM]["state"] == "ACTIVE", bot.state[SYM]["state"]
        assert stub.calls == 1                                  # still just the one HUNTING call
        assert len(h.sent) == 1                                 # exactly one new-signal message
        assert "🟢 BUY" in h.sent[0] and "Model conviction" in h.sent[0]
        assert "Confidence" not in h.sent[0]                    # honesty relabel held
        active = journal.load_active_signals(con, SYM)
        assert len(active) == 1                                 # durable ACTIVE row on disk
        assert active[0]["entry"] == 4000.0
        assert active[0]["sl"] == 3992.0 and active[0]["tp"] == 4016.0   # sl_tp_prices
        assert len(h.pushes) == 2

        # --- Cycle 3: a same-direction opportunity while ACTIVE → STAYS QUIET, no predict ---
        h.tape.update(bar=1, price=4008.0, high=4010.0, low=3995.0)   # inside SL 3992 / TP 4016
        h.tick_clock()
        bot.cycle()
        assert bot.state[SYM]["state"] == "ACTIVE"
        assert stub.calls == 1                                  # ZERO predict calls while ACTIVE
        assert len(h.sent) == 1                                 # no second signal
        assert len(journal.load_active_signals(con, SYM)) == 1  # still exactly one setup
        assert len(h.pushes) == 3                               # push still every tick

        # --- Cycle 4: price prints through TP → resolve WIN → COOLDOWN + outcome message ---
        h.tape.update(bar=2, price=4018.0, high=4020.0, low=4014.0)   # high 4020 >= TP 4016
        h.tick_clock()
        bot.cycle()
        assert bot.state[SYM]["state"] == "COOLDOWN", bot.state[SYM]["state"]
        assert stub.calls == 1                                  # never called across the ACTIVE life
        assert len(h.sent) == 2                                 # the outcome message broke silence
        assert "✅ WIN" in h.sent[1]
        assert "outcome inferred from polled" in h.sent[1]      # read-only disclaimer
        assert journal.load_active_signals(con, SYM) == []      # slot released
        row = con.execute("SELECT outcome, reason, exit_price FROM signals "
                          "WHERE symbol=? AND status='resolved'", (SYM,)).fetchone()
        assert row[0] == "WIN" and row[1] == "tp" and row[2] == 4016.0, row
        assert len(h.pushes) == 4
    finally:
        _cleanup(con, path, d)


# --------------------------------------------------------------------------- push never blocked
def test_push_runs_every_tick_while_predict_in_flight():
    con, path, d = _fresh_db()
    try:
        h = Harness()
        block = threading.Event()
        stub = PredictStub(_FRESH_BUY, block=block)             # predict will hang until released
        bot = _make_bot(con, h, stub, BudgetStub(grant=True))

        bot.cycle()                                             # dispatch → predict hangs
        assert bot.state[SYM]["pending"] is not None
        assert stub.calls == 1
        assert bot.state[SYM]["state"] == "HUNTING"
        base = len(h.pushes)
        assert base == 1

        # While the predict is stuck in its background thread, the loop keeps pushing every tick
        # and does NOT re-dispatch (one in flight at a time).
        for _ in range(3):
            h.tick_clock()
            bot.cycle()
        assert stub.calls == 1                                  # not re-dispatched while in flight
        assert bot.state[SYM]["state"] == "HUNTING"             # blocked predict can't fire
        assert len(h.pushes) == base + 3                        # pushed on every one of those ticks

        # Release the predict → it completes → the next tick consumes it and fires.
        block.set()
        bot.wait_for_pending()
        h.tick_clock()
        bot.cycle()
        assert bot.state[SYM]["state"] == "ACTIVE", bot.state[SYM]["state"]
        assert len(h.sent) == 1
    finally:
        _cleanup(con, path, d)


# --------------------------------------------------------------------------- restart rehydrate
def test_restart_rehydrate_does_not_refire_open_setup():
    con, path, d = _fresh_db()
    try:
        h = Harness()
        ts0 = h.now()
        # An open setup already on disk (as if fired before a crash/restart).
        journal.log_signal(con, dict(_FRESH_BUY), SYM, 4000.0, 3992.0, 4016.0, ts=ts0)
        assert len(journal.load_active_signals(con, SYM)) == 1

        # A fresh process: new SignalBot on the SAME db, rehydrate from disk.
        stub = PredictStub(_FRESH_BUY)
        bot = _make_bot(con, h, stub, BudgetStub(grant=True))
        bot.rehydrate()
        assert bot.state[SYM]["state"] == "ACTIVE"              # resumed ACTIVE, not re-fired

        # A tick where price has NOT hit either barrier: stays ACTIVE, predict never called,
        # nothing re-notified, and the row is neither duplicated nor orphaned.
        h.tape.update(bar=9, price=4005.0, high=4010.0, low=3995.0)
        h.tick_clock()
        bot.cycle()
        assert bot.state[SYM]["state"] == "ACTIVE"
        assert stub.calls == 0                                  # no LLM on a rehydrated ACTIVE setup
        assert h.sent == []                                     # rehydrate never re-notifies
        assert len(journal.load_active_signals(con, SYM)) == 1  # exactly one, not a duplicate
        assert len(h.pushes) == 1                               # push still runs
    finally:
        _cleanup(con, path, d)


# --------------------------------------------------------------------------- predictor failure
def test_predictor_unavailable_triggers_llm_cooldown_not_a_fire():
    con, path, d = _fresh_db()
    try:
        h = Harness()
        stub = PredictStub(sb.PredictorUnavailable("claude throttled (429)"))
        bot = _make_bot(con, h, stub, BudgetStub(grant=True), eval_sec=300.0)  # real spacing

        bot.cycle()                                            # dispatch
        bot.wait_for_pending()
        h.tick_clock()
        bot.cycle()                                            # consume → PredictorUnavailable
        S = bot.state[SYM]
        assert S["state"] == "HUNTING"                        # a broken predictor is NOT a signal
        assert S["llm_fail_count"] == 1
        assert S["llm_cooldown"] > h.now()                    # exponential backoff armed (>= EVAL_SEC)
        assert journal.load_active_signals(con, SYM) == []    # nothing fired
        assert h.sent == []                                   # no signal message
    finally:
        _cleanup(con, path, d)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"OK  {fn.__name__}")
    print(f"\nall {len(fns)} signal-loop dry-run checks passed")
