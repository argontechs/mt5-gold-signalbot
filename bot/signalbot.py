"""Signal bot — READ-ONLY, personal insight only. NEVER trades.

Phase 5: the continuous state machine that makes this "behave like a signal group, not an
hourly clock". It attaches to a SECOND MT5 terminal that YOU logged into your LIVE account
with the INVESTOR (read-only) password, watches gold, and — only on a *fresh, confident*
setup — fires one trade IDEA to your phone, then goes quiet and watches that idea to its
outcome. Two structural guarantees it can't trade:
  (1) the investor login is server-side read-only, and
  (2) this file contains NO order-placement / login code — the merge gate
      (tools/no_order_code.sh) scans this read-only surface and fails if any appears.

Design (spec §4/§5/§8):
  * Per-symbol state machine — HUNTING / ACTIVE / COOLDOWN (§4.3).
  * TWO clocks (§4.1): a ~POLL_SEC price/resolution tick, and a slower EVAL_SEC LLM cadence.
  * Every tick, FIRST and UNCONDITIONALLY: build+push the account snapshot AND, for ACTIVE
    symbols, check SL/TP resolution over the max-High/min-Low since the last poll. These are
    NEVER blocked by the LLM — the LLM (HUNTING only) runs LAST, in a BACKGROUND THREAD, and
    its result is consumed on a later tick (§4.9). While ACTIVE the predictor is NEVER called
    (the primary shared-budget cost bound + group-like quiet).
  * Honesty is the crux (§5.6/§8): the new-signal message carries the relabelled model
    conviction (never a bare "Confidence"), the running all-in-expectancy scoreboard with the
    SAME prominence as entry/SL/TP, and a no-edge footer; the outcome message carries the
    read-only-approximation disclaimer and the same no-edge footer.

Module top stays LIGHT (stdlib + import-safe bot modules only). MetaTrader5 and the
pandas/MT5-facing bot.mt5read are imported LAZILY inside main(), so importing this module can
never reach broker/order/pandas code (tools/check_readonly_imports.py + tools/no_order_code.sh).

Local dry check (no MT5/network):  python3 bot/signalbot.py --selftest
"""
import logging
import os
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request

if __name__ == "__main__" and __package__ in (None, ""):
    # allow `python3 bot/signalbot.py` to resolve the `bot` package
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Import-safe surface ONLY (stdlib-backed): journal (sqlite3), pricing (pure),
# predictor (subprocess), signal_core (pure), snapshot + pusher (stdlib). NONE of these pull
# in pandas / MetaTrader5 / bot.executor. recent_df/resolve_symbol are imported lazily in main().
from bot import journal
from bot import predictor
from bot import signal_core
from bot import snapshot as snapshot_mod
from bot import pusher as pusher_mod
from bot import llm_budget
from bot.pricing import sl_tp_prices
from bot.predictor import build_snapshot, guarded_predict, PredictorUnavailable  # noqa: F401

log = logging.getLogger("signalbot")


# ============================================================================================
# Config (env-overridable, spec Appendix). Read once at import; tests inject overrides.
# ============================================================================================
def _f(name, default):
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


def _i(name, default):
    try:
        return int(float(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return int(default)


PLAN = os.environ.get("SIGNAL_PLAN", "max").lower()
POLL_SEC = _f("SIGNAL_POLL_SEC", 60)                       # §4.1 outer/resolution tick
EVAL_SEC = _f("SIGNAL_EVAL_SEC", 900 if PLAN == "pro" else 300)  # §4.1 min LLM spacing (HUNTING)
CONF_MIN = _f("SIGNAL_CONF_MIN", 60)                       # §5.4 fire threshold (>=)
MATERIAL_ATR_FRAC = _f("SIGNAL_MATERIAL_ATR", 0.15)        # §4.4 skip LLM if tape barely moved
FRESH_ATR_FRAC = _f("SIGNAL_FRESH_ATR", 0.5)              # §4.7 ATR-keyed dedup
MIN_SL_ATR_FRAC = _f("SIGNAL_MIN_SL_ATR", 0.5)           # §5.4 min-SL guard
COMMISSION_USD_RT = _f("SIGNAL_COMMISSION_RT", 0.0)       # §5.5 round-trip commission for net-R
COOLDOWN_SEC = _f("SIGNAL_COOLDOWN", 1800)               # §4.7 refractory floor
HORIZON_SEC = _f("SIGNAL_MAX_AGE", 86400)                # §5.5 expire an unresolved ACTIVE
STALE_POLLS = _i("SIGNAL_STALE_POLLS", 3)                # §4.6 non-advancing reads => closed
MARKET_IDLE_SEC = _f("SIGNAL_IDLE", 900)                 # §4.6 sleep while closed (never ACTIVE)
PREDICT_TIMEOUT = min(_f("SIGNAL_PREDICT_TIMEOUT", 90), 180)   # §4.9 bounded predict, ceiling 180
LLM_FAIL_ALERT_N = _i("SIGNAL_LLM_FAIL_N", 5)           # §4.1a consecutive fails => Telegram alert
LLM_COOLDOWN_MAX = 1800.0                                 # §4.1a exponential backoff ceiling
PUSH_INTERVAL_S = _f("MT5_PUSH_INTERVAL", 45)           # §6.3 snapshot cadence

TERMINAL_PATH = os.environ.get("SIGNAL_MT5_PATH", r"C:\MT5-Live\terminal64.exe")
SIGNAL_DB = os.environ.get("SIGNAL_DB", str(
    __import__("pathlib").Path(__file__).resolve().parent.parent / "signals.db"))
EXPECTED_LOGIN = os.environ.get("SIGNAL_EXPECTED_LOGIN")   # required in production (§4.8)
ALLOW_LIVE_TRADE = os.environ.get("SIGNAL_ALLOW_LIVE", "").lower() in ("1", "true", "yes")
SYMBOLS = [s.strip() for s in os.environ.get("SIGNAL_SYMBOLS", "XAUUSD.stp").split(",") if s.strip()]

TG_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
PUSH_URL = os.environ.get("MT5_PUSH_URL", "https://mt5.argontechs.dev/ingest")
PUSH_TOKEN = os.environ.get("MT5_PUSH_TOKEN", "")


# ============================================================================================
# Honesty strings (spec §5.6/§8) — the "no implied edge" invariant. Shared as constants so the
# content-assertion gate (tests/test_signal_messages.py, review-#2 HIGH #2) checks the SAME text.
# ============================================================================================
CONVICTION_QUALIFIER = "(self-rated, uncalibrated — NOT a win probability)"
NO_EDGE_LINE = (
    "⚠ This engine tested ~52.8% direction (coin-flip); no edge is proven — "
    "following such calls net of spread has historically lost money."
)
READONLY_DISCLAIMER = (
    "— outcome inferred from polled bar High/Low (read-only; a wick between polls may be "
    "mis-ordered, resolved pessimistically as a loss) · R is net of an ESTIMATED round-trip "
    "cost, a real fill may differ"
)
FOOTER = "insight only, not advice · you decide"
SCOREBOARD_HEADER = "── scoreboard (net of est. costs) ──"
_OUTCOME_HEAD = {"WIN": "✅ WIN", "LOSS": "❌ LOSS", "EXPIRED": "⌛ EXPIRED"}


# ============================================================================================
# Message builders (§5.6). Pure string formatting — no MT5, no network, no clock.
# ============================================================================================
def _fmt_r(v):
    """Signed R value, or 'n/a' below the minimum resolved sample."""
    return "n/a" if v is None else f"{v:+.2f}R"


def _fmt_pct(v):
    return "n/a" if v is None else f"{v:.0f}%"


def _fmt_hold(sec):
    sec = int(max(0, sec))
    return f"{sec // 3600}h{(sec % 3600) // 60:02d}m"


def _scoreboard_lines(stats):
    """The running scoreboard (§5.6/§8): all-in expectancy over WIN+LOSS+EXPIRED is the PRIMARY
    number, with one consistent W/L/E count set, the secondary win-rate-of-resolved, the SEPARATE
    EXPIRED mean-R, and the confidence-bucketed hit-rate. Shown with entry/SL/TP prominence."""
    stats = stats or {}
    fired = stats.get("fired", 0)
    win = stats.get("win", 0)
    loss = stats.get("loss", 0)
    exp = stats.get("expired", 0)
    line1 = (f" {fired} fired · all-in expectancy {_fmt_r(stats.get('all_in_expectancy_r'))} · "
             f"W/L/E {win}/{loss}/{exp} · win {_fmt_pct(stats.get('win_rate_of_resolved'))} "
             f"(of resolved)")
    by = stats.get("by_conf", {}) or {}

    def _bucket(key):
        d = by.get(key, {}) or {}
        return f"{key} {_fmt_pct(d.get('win_pct'))}"

    line2 = (f" by conviction: {_bucket('60-69')} · {_bucket('70-79')} · {_bucket('80+')}   "
             f"(higher self-rating ≠ higher hit-rate)")
    line3 = f" EXPIRED mean-R {_fmt_r(stats.get('expired_r'))} (counted in all-in, shown separately)"
    return [SCOREBOARD_HEADER, line1, line2, line3]


def build_signal_message(symbol, p, entry, sl, tp, stats):
    """New-signal message (§5.6). Carries entry/SL/TP + R:R, the RELABELLED model conviction
    (never a bare 'Confidence'), the one-line why, the running scoreboard with entry/SL/TP
    prominence, and the no-edge footer."""
    direction = p["direction"]
    sl_usd = float(p["sl_usd"])
    tp_usd = float(p["tp_usd"])
    rr = (tp_usd / sl_usd) if sl_usd else 0.0
    head = "🟢 BUY" if direction == "BUY" else "🔴 SELL"
    lines = [
        f"{head}  {symbol}",
        (f"Entry {entry:.2f}   SL {sl:.2f} (-${sl_usd:.0f} risk)   "
         f"TP {tp:.2f} (+${tp_usd:.0f} reward)   R:R 1:{rr:.1f}"),
        f"Model conviction: {float(p['conf']):.0f}% {CONVICTION_QUALIFIER}",
        f"Why: {p.get('why', '')}",
    ]
    lines += _scoreboard_lines(stats)
    lines.append(NO_EDGE_LINE)
    lines.append(FOOTER)
    return "\n".join(lines)


def build_outcome_message(symbol, sig, outcome, exit_px, r_mult, reason, stats, held_sec=None):
    """Outcome message (§5.6) — breaks silence once. Header (✅ WIN=TP / ❌ LOSS=SL / ⌛ EXPIRED),
    entry→exit, realized NET R, hold time, the same scoreboard, the read-only approximation
    disclaimer, and the no-edge footer."""
    head = _OUTCOME_HEAD.get(outcome, outcome)
    direction = sig.get("direction", "")
    entry = float(sig.get("entry", 0.0))
    tag = f" ({direction}·{reason})" if reason else f" ({direction})"
    hold = f"   Held {_fmt_hold(held_sec)}" if held_sec is not None else ""
    lines = [
        f"{head}  {symbol}{tag}",
        f"Entry {entry:.2f} → exit {float(exit_px):.2f}   {_fmt_r(r_mult)} (net of est. costs){hold}",
    ]
    lines += _scoreboard_lines(stats)
    lines.append(READONLY_DISCLAIMER)
    lines.append(NO_EDGE_LINE)
    lines.append(FOOTER)
    return "\n".join(lines)


def send_telegram(text):
    """Default delivery — push to the user's own Telegram bot; console fallback if unconfigured.
    The token is NEVER interpolated into a logged URL or exception (§5.6 MED)."""
    if not (TG_TOKEN and TG_CHAT):
        print("[signal] (Telegram not set) ->\n" + text)
        return
    data = urllib.parse.urlencode({"chat_id": TG_CHAT, "text": text}).encode()
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=15)
    except Exception as ex:
        log.warning("[signal] telegram send failed: %s", type(ex).__name__)  # no token/text


# ============================================================================================
# Tape + background-prediction plumbing
# ============================================================================================
class _Tape:
    """A snapshot of the read-only tape for one poll. `bars` = list of (bar_open, high, low) so
    the ACTIVE resolution can scan every bar since the last poll without pandas."""
    __slots__ = ("bar", "price", "atr", "snap", "bars")

    def __init__(self, bar, price, atr, snap, bars):
        self.bar, self.price, self.atr, self.snap, self.bars = bar, price, atr, snap, bars


class _Prediction:
    """Result slot for one background predict() call."""
    __slots__ = ("done", "result", "error")

    def __init__(self):
        self.done = threading.Event()
        self.result = None
        self.error = None


def _extremes_since(bars, last_bar):
    """Max-High / min-Low over every bar with open-time > last_bar, plus the live forming bar
    (§4.5). Falls back to just the last bar when nothing is newer or last_bar is None."""
    if last_bar is None:
        seg = [bars[-1]]
    else:
        seg = [b for b in bars if b[0] > last_bar]
        if not seg:
            seg = [bars[-1]]
    return max(b[1] for b in seg), min(b[2] for b in seg)


# ============================================================================================
# The state machine
# ============================================================================================
class SignalBot:
    """Continuous per-symbol HUNTING/ACTIVE/COOLDOWN monitor (§4/§5).

    Everything MT5/network/LLM-facing is dependency-injected, so the whole machine is unit-
    testable with a fake mt5, a stubbed predict, a stub pusher and an in-memory clock — no
    broker, no network, no pandas.
    """

    def __init__(self, mt5, con, symbols, *,
                 recent_df=None, read_tape=None, predict_fn=None,
                 build_snapshot_fn=build_snapshot, snapshot_fn=None, push_fn=None,
                 send_fn=send_telegram, budget=None, server_offset=0.0,
                 push_url=None, push_token="", read_only_confirmed=True,
                 now_fn=time.time,
                 eval_sec=EVAL_SEC, poll_sec=POLL_SEC, market_idle_sec=MARKET_IDLE_SEC,
                 cooldown_sec=COOLDOWN_SEC, conf_min=CONF_MIN,
                 material_atr_frac=MATERIAL_ATR_FRAC, min_sl_atr_frac=MIN_SL_ATR_FRAC,
                 fresh_atr_frac=FRESH_ATR_FRAC, horizon_sec=HORIZON_SEC,
                 commission_usd=COMMISSION_USD_RT, stale_polls=STALE_POLLS,
                 predict_timeout=PREDICT_TIMEOUT, llm_fail_alert_n=LLM_FAIL_ALERT_N,
                 push_interval=PUSH_INTERVAL_S):
        self.mt5 = mt5
        self.con = con
        self.symbols = list(symbols)
        self.recent_df = recent_df
        self.build_snapshot = build_snapshot_fn
        self.read_tape = read_tape if read_tape is not None else self._default_read_tape
        self.predict_fn = predict_fn if predict_fn is not None else (
            lambda snap: guarded_predict(snap, timeout=self.predict_timeout))
        self.snapshot_fn = snapshot_fn if snapshot_fn is not None else snapshot_mod.build_account_snapshot
        self.push_fn = push_fn if push_fn is not None else pusher_mod.push
        self.send = send_fn
        self.budget = budget if budget is not None else llm_budget.default_budget()
        self.server_offset = server_offset
        self.push_url = push_url if push_url is not None else PUSH_URL
        self.push_token = push_token
        self.read_only_confirmed = read_only_confirmed
        self.now = now_fn

        # tunables
        self.eval_sec = eval_sec
        self.poll_sec = poll_sec
        self.market_idle_sec = market_idle_sec
        self.cooldown_sec = cooldown_sec
        self.conf_min = conf_min
        self.material_atr_frac = material_atr_frac
        self.min_sl_atr_frac = min_sl_atr_frac
        self.fresh_atr_frac = fresh_atr_frac
        self.horizon_sec = horizon_sec
        self.commission_usd = commission_usd
        self.stale_polls = stale_polls
        self.predict_timeout = predict_timeout
        self.llm_fail_alert_n = llm_fail_alert_n
        self.push_interval = push_interval

        self.state = {s: self._new_state() for s in self.symbols}
        self._last_push = 0.0
        self._last_open_map = {s: False for s in self.symbols}

    # ---- state ----------------------------------------------------------------------------
    @staticmethod
    def _new_state():
        return {
            "state": "HUNTING",
            "last_eval_ts": 0.0, "last_eval_px": None, "last_eval_bar": None,
            "last_proc_bar": None, "active": None, "last_fired": None,
            "cooldown_until": 0.0, "cooldown_bar": None,
            "llm_cooldown": 0.0, "llm_cooldown_len": 0.0, "llm_fail_count": 0,
            "tick_hist": [], "pending": None,
        }

    # ---- tape read (production default; overridable for tests) -----------------------------
    def _default_read_tape(self, sym):
        if self.recent_df is None:
            return None
        df = self.recent_df(self.mt5, sym)
        if df is None or len(df) < 2:
            return None
        snap, price = self.build_snapshot(df)
        atr = float(df["atr"].iloc[-1])
        bars = list(zip(list(df.index),
                        [float(x) for x in df["High"]],
                        [float(x) for x in df["Low"]]))
        return _Tape(bars[-1][0], float(price), atr, snap, bars)

    def _tick(self, sym):
        try:
            return self.mt5.symbol_info_tick(sym)
        except Exception:
            return None

    def _spread(self, sym):
        t = self._tick(sym)
        if t is None:
            return 0.0
        try:
            return max(float(t.ask) - float(t.bid), 0.0)
        except Exception:
            return 0.0

    # ---- startup rehydration (§5.3): ACTIVE + COOLDOWN, never re-fire, never re-notify ------
    def _most_recent_resolved(self, sym):
        cur = self.con.execute(
            "SELECT * FROM signals WHERE symbol=? AND status='resolved' "
            "ORDER BY ts_resolved DESC LIMIT 1", (sym,))
        rows = journal._rows_as_dicts(cur)
        return rows[0] if rows else None

    def rehydrate(self):
        """Rebuild in-memory state from signals.db across ALL symbols (§5.3). An open setup
        resumes ACTIVE (never re-fired); a just-resolved one reconstructs COOLDOWN + seeds
        last_fired so is_fresh() has a reference. No messages are sent."""
        now = self.now()
        active_by_sym = {r["symbol"]: r for r in journal.load_active_signals(self.con)}
        for sym in self.symbols:
            S = self._new_state()
            a = active_by_sym.get(sym)
            if a is not None:
                S["state"] = "ACTIVE"
                S["active"] = a
                S["last_proc_bar"] = None
                S["last_fired"] = {"dir": a["direction"], "entry": a["entry"], "ts": a["ts_fired"]}
            else:
                r = self._most_recent_resolved(sym)
                if r is not None and (r.get("ts_resolved") or 0) + self.cooldown_sec > now:
                    S["state"] = "COOLDOWN"
                    S["cooldown_until"] = (r["ts_resolved"] or 0) + self.cooldown_sec
                else:
                    S["state"] = "HUNTING"
                if r is not None:
                    S["last_fired"] = {"dir": r["direction"], "entry": r["entry"], "ts": r["ts_fired"]}
            self.state[sym] = S
        return self.state

    # ---- one loop tick --------------------------------------------------------------------
    def cycle(self):
        """One POLL_SEC tick (§4.9). Order is load-bearing:
          0) compute market_open ONCE per symbol, cache it (review-#2 MED);
          1) PUSH the account snapshot — FIRST and UNCONDITIONALLY, never blocked by the LLM;
          2) ACTIVE resolution + COOLDOWN clearing (market-open symbols) — before any predict;
          3) HUNTING predict — LAST, dispatched to a background thread / consumed on a later tick.
        """
        now = self.now()
        open_map = self._compute_market_open()
        self._last_open_map = open_map

        # 1) push first & unconditional
        self._maybe_push(now)

        # 2) resolution / cooldown (never behind an LLM call)
        for sym in self.symbols:
            if not open_map[sym]:
                continue
            S = self.state[sym]
            if S["state"] == "ACTIVE":
                self._tick_active(sym, S, now)
            elif S["state"] == "COOLDOWN" and self._cooldown_cleared(sym, S, now):
                S["state"] = "HUNTING"

        # 3) HUNTING LLM last, off the critical path
        for sym in self.symbols:
            S = self.state[sym]
            if S["state"] == "HUNTING" and open_map[sym]:
                self._tick_hunting(sym, S, now)

    def _compute_market_open(self):
        open_map = {}
        for sym in self.symbols:
            S = self.state[sym]
            t = self._tick(sym)
            tick_time = None if t is None else getattr(t, "time", None)
            is_open, new_hist = signal_core.market_open(tick_time, S["tick_hist"],
                                                        stale_polls=self.stale_polls)
            S["tick_hist"] = new_hist
            open_map[sym] = bool(is_open)
        return open_map

    # ---- push (never raises into the loop) -------------------------------------------------
    def _maybe_push(self, now):
        if not self.read_only_confirmed:
            return
        if (now - self._last_push) < self.push_interval:
            return
        self._last_push = now
        try:
            snap = self.snapshot_fn(self.mt5, self.server_offset)
            self.push_fn(snap, self.push_url, self.push_token)
        except Exception as ex:
            log.warning("[signal] push error (ignored): %s", type(ex).__name__)

    # ---- ACTIVE tick (§4.5): no LLM; scan all bars since last poll --------------------------
    def _tick_active(self, sym, S, now):
        tape = self.read_tape(sym)
        if tape is None:
            return
        a = S["active"]
        high, low = _extremes_since(tape.bars, S.get("last_proc_bar"))
        S["last_proc_bar"] = tape.bar
        a["last_session_price"], a["last_session_ts"] = tape.price, now   # weekend EXPIRED ref

        hit = signal_core.resolution(a["direction"], a["sl"], a["tp"], high, low)
        if hit == "SL":
            outcome, exit_px, reason = "LOSS", a["sl"], "sl"
        elif hit == "TP":
            outcome, exit_px, reason = "WIN", a["tp"], "tp"
        elif (now - a["ts_fired"]) >= a["horizon_sec"]:
            outcome, exit_px, reason = "EXPIRED", tape.price, "horizon"
        else:
            return   # neither barrier touched, not expired → stay ACTIVE, stay quiet

        spread = self._spread(sym)
        r_mult = signal_core.net_r(a["direction"], a["entry"], exit_px,
                                   a["sl_usd"], a["tp_usd"], spread, self.commission_usd)
        journal.resolve_signal(self.con, a["id"], outcome, exit_px, r_mult, reason, ts=now)
        S["last_fired"] = {"dir": a["direction"], "entry": a["entry"], "ts": a["ts_fired"]}
        S["state"] = "COOLDOWN"
        S["cooldown_until"] = now + self.cooldown_sec
        S["cooldown_bar"] = tape.bar
        S["active"] = None
        try:
            self.send(build_outcome_message(sym, a, outcome, exit_px, r_mult, reason,
                                            journal.signal_stats(self.con),
                                            held_sec=now - a["ts_fired"]))
        except Exception as ex:
            log.warning("[signal] outcome notify failed: %s", type(ex).__name__)

    def _cooldown_cleared(self, sym, S, now):
        """COOLDOWN clears when COOLDOWN_SEC elapses OR a new H1 bar forms, whichever first (§4.7)."""
        if now >= S["cooldown_until"]:
            return True
        if S.get("cooldown_bar") is not None:
            tape = self.read_tape(sym)
            if tape is not None and tape.bar != S["cooldown_bar"]:
                return True
        return False

    # ---- HUNTING tick (§4.4): budgeted, throttled, gated, BACKGROUND-threaded LLM ----------
    def _tick_hunting(self, sym, S, now):
        # Consume a completed background prediction first (push/resolution already ran this tick).
        if S.get("pending") is not None:
            self._consume_predict(sym, S, now)
            return
        if now < S.get("llm_cooldown", 0.0):
            return                                   # §4.1a predictor-failure backoff
        if (now - S.get("last_eval_ts", 0.0)) < self.eval_sec:
            return                                   # LLM throttle
        tape = self.read_tape(sym)
        if tape is None:
            return
        # material-change pre-filter: skip the LLM unless the tape actually moved this bar.
        if (S.get("last_eval_px") is not None
                and abs(tape.price - S["last_eval_px"]) < self.material_atr_frac * tape.atr
                and tape.bar == S.get("last_eval_bar")):
            return
        if not self.budget.acquire("signal", priority="normal"):
            S["last_eval_ts"] = now                  # denial == a spent slot; no claw-back (§4.1)
            return
        S["last_eval_ts"], S["last_eval_px"], S["last_eval_bar"] = now, tape.price, tape.bar
        self._dispatch_predict(S, tape)

    def _dispatch_predict(self, S, tape):
        """Run predict() in a daemon thread; the outer loop keeps pushing/resolving every tick
        (§4.9). The result is consumed on a later tick."""
        pred = _Prediction()
        S["pending"] = {"pred": pred, "price": tape.price, "atr": tape.atr,
                        "bar": tape.bar, "snap": tape.snap}
        snap = tape.snap

        def _work():
            try:
                pred.result = self.predict_fn(snap)
            except BaseException as ex:               # noqa: BLE001 — carried out of the thread
                pred.error = ex
            finally:
                pred.done.set()

        threading.Thread(target=_work, daemon=True).start()

    def _consume_predict(self, sym, S, now):
        pend = S["pending"]
        if pend is None:
            return
        if not pend["pred"].done.is_set():
            return                                    # still in flight — try a later tick
        S["pending"] = None
        pred = pend["pred"]
        if pred.error is not None:
            if isinstance(pred.error, PredictorUnavailable):
                self._on_predictor_failure(sym, S, now)   # §4.1a exponential LLM cooldown
            else:
                log.warning("[signal] predict error (ignored): %s", type(pred.error).__name__)
            return
        # clean run → reset the failure backoff
        S["llm_fail_count"] = 0
        S["llm_cooldown_len"] = 0.0
        p = pred.result
        if not p or p.get("direction") in (None, "NONE", "FLAT"):
            return                                    # genuine quiet market
        price, atr, bar = pend["price"], pend["atr"], pend["bar"]
        pred_id = journal.log_prediction(self.con, p["direction"], p["conf"],
                                         p["sl_usd"], p["tp_usd"], p.get("why", ""),
                                         pend.get("snap", ""), ts=now,
                                         ref_price=price, ref_ts=now)   # unbiased scorer sample (§8)
        self._maybe_fire(sym, S, p, price, atr, bar, pred_id, now)

    def _on_predictor_failure(self, sym, S, now):
        S["llm_fail_count"] = S.get("llm_fail_count", 0) + 1
        length = self.eval_sec if not S.get("llm_cooldown_len") else min(
            S["llm_cooldown_len"] * 2, LLM_COOLDOWN_MAX)
        S["llm_cooldown_len"] = length
        S["llm_cooldown"] = now + length
        log.warning("[signal] predictor unavailable on %s: backoff %.0fs (fail #%d)",
                    sym, length, S["llm_fail_count"])
        if S["llm_fail_count"] >= self.llm_fail_alert_n:
            try:
                self.send(f"⚠ [signal] predictor unavailable {S['llm_fail_count']}x in a row on "
                          f"{sym} — a broken predictor is NOT a quiet market. Check Claude CLI/quota.")
            except Exception:
                pass

    def _maybe_fire(self, sym, S, p, price, atr, bar, pred_id, now):
        spread = self._spread(sym)
        fire = (p["direction"] in ("BUY", "SELL")
                and float(p["conf"]) >= self.conf_min
                and float(p["sl_usd"]) >= max(self.min_sl_atr_frac * atr, spread)   # §5.4 min-SL
                and float(p["tp_usd"]) > 0
                and signal_core.is_fresh(p["direction"], price, S["last_fired"], atr,
                                         k=self.fresh_atr_frac))                     # §4.7
        if not fire:
            return
        sl, tp = sl_tp_prices(p["direction"], price, p["sl_usd"], p["tp_usd"])       # bot.pricing
        try:
            journal.log_signal(self.con, p, sym, price, sl, tp, pred_id=pred_id,
                               horizon_sec=self.horizon_sec, ts=now)                 # durable BEFORE notify
        except sqlite3.IntegrityError:
            rows = journal.load_active_signals(self.con, sym)                        # adopt live row
            if rows:
                S["active"] = rows[0]
                S["state"] = "ACTIVE"
            return
        rows = journal.load_active_signals(self.con, sym)
        S["active"] = rows[0] if rows else None
        S["last_fired"] = {"dir": p["direction"], "entry": price, "ts": now}
        S["last_proc_bar"] = bar
        S["state"] = "ACTIVE"                                                        # go quiet
        try:
            self.send(build_signal_message(sym, p, price, sl, tp, journal.signal_stats(self.con)))
        except Exception as ex:
            log.warning("[signal] signal notify failed: %s", type(ex).__name__)

    def wait_for_pending(self, timeout=5.0):
        """Block until every in-flight background prediction has completed. Used for a graceful
        drain and to make the dry-run test deterministic; a no-op when nothing is pending."""
        for S in self.state.values():
            pend = S.get("pending")
            if pend is not None:
                pend["pred"].done.wait(timeout)

    # ---- production run loop ---------------------------------------------------------------
    def run_forever(self, ensure_connected=None):
        while True:
            try:
                if ensure_connected is not None:
                    ensure_connected()
                self.cycle()
            except Exception as ex:                     # one tick never kills the bot
                log.warning("[signal] loop error: %s", ex)
            any_active = any(S["state"] == "ACTIVE" for S in self.state.values())
            any_open = any(self._last_open_map.values())
            idle = (not any_open) and (not any_active)   # never idle-sleep while ACTIVE (§4.9)
            time.sleep(self.market_idle_sec if idle else self.poll_sec)


# ============================================================================================
# main() — MT5 + bot.mt5read imported LAZILY here so the module top stays read-only/import-safe.
# ============================================================================================
def _compute_server_offset(mt5, sym, samples=5):
    """Server offset = median(tick.time - time.time()) over a few fresh ticks (§4.6)."""
    diffs = []
    for _ in range(samples):
        t = mt5.symbol_info_tick(sym)
        if t is not None and getattr(t, "time", 0):
            diffs.append(float(t.time) - time.time())
        time.sleep(0.2)
    if not diffs:
        return 0.0
    diffs.sort()
    return diffs[len(diffs) // 2]


def _connect_or_die(mt5):
    """Attach to terminal B by PATH, assert expected login, fail-closed on trade_allowed (§4.8)."""
    if not mt5.initialize(path=TERMINAL_PATH):
        raise SystemExit(f"[signal] initialize failed for {TERMINAL_PATH}: {mt5.last_error()}")
    acct = mt5.account_info()
    if acct is None:
        raise SystemExit("[signal] account_info() is None — is terminal B logged in? (fail-closed)")
    if EXPECTED_LOGIN and str(acct.login) != str(EXPECTED_LOGIN):
        raise SystemExit(f"[signal] login mismatch: attached #{acct.login}, expected "
                         f"#{EXPECTED_LOGIN} — refusing to run")
    if acct.trade_allowed and not ALLOW_LIVE_TRADE:
        raise SystemExit("[signal] trade_allowed==True (not an investor/read-only login) — refusing")
    log.info("[signal] connected #%s AutoTrading=%s (soft check) — read-only via investor password",
             acct.login, "off" if not acct.trade_allowed else "ON")
    return acct


def ensure_connected(mt5, path, expected_login):
    """Lightweight reconnect used by run_forever: re-attach by PATH and re-assert identity."""
    if (mt5.terminal_info() is not None and mt5.account_info() is not None):
        return True
    mt5.shutdown()
    delay = 5
    while True:
        if mt5.initialize(path=path):
            acct = mt5.account_info()
            if acct is not None:
                if expected_login and str(acct.login) != str(expected_login):
                    raise SystemExit(f"[signal] login mismatch on reconnect #{acct.login}")
                if acct.trade_allowed and not ALLOW_LIVE_TRADE:
                    raise SystemExit("[signal] trade_allowed==True on reconnect — refusing")
                return True
            mt5.shutdown()
        log.warning("[signal] MT5 unreachable, retrying in %ss", delay)
        time.sleep(delay)
        delay = min(delay * 2, 300)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("[signal] config: SIGNAL_DB=%s commission_rt=$%.2f conf_min=%s eval_sec=%s "
             "horizon_sec=%s symbols=%s", SIGNAL_DB, COMMISSION_USD_RT, CONF_MIN, EVAL_SEC,
             HORIZON_SEC, SYMBOLS)
    import MetaTrader5 as mt5
    from bot.mt5read import recent_df, resolve_symbol   # lazy: keeps module top pandas/MT5-free

    _connect_or_die(mt5)
    syms = [resolve_symbol(mt5, s) for s in SYMBOLS]
    for s in syms:
        mt5.symbol_select(s, True)
    server_offset = _compute_server_offset(mt5, syms[0])

    con = journal.connect(SIGNAL_DB)
    journal.ensure_signals_table(con)
    log.info("[signal] %s", llm_budget.default_budget().describe())

    bot = SignalBot(mt5, con, syms, recent_df=recent_df, server_offset=server_offset,
                    push_url=PUSH_URL, push_token=PUSH_TOKEN, read_only_confirmed=True)
    bot.rehydrate()
    summary = ", ".join(f"{s}:{bot.state[s]['state']}" for s in syms)
    log.info("[signal] rehydrated state — %s. Read-only signal loop started.", summary)
    try:
        bot.send(f"[signal] started — {summary} · read-only, insight only")
    except Exception:
        pass
    bot.run_forever(ensure_connected=lambda: ensure_connected(mt5, TERMINAL_PATH, EXPECTED_LOGIN))


def _selftest():
    """Pure message-builder honesty check — no MT5, no network, no clock."""
    stats = {"fired": 41, "win": 18, "loss": 22, "expired": 1,
             "all_in_expectancy_r": -0.04, "win_rate_of_resolved": 45.0, "expired_r": -0.20,
             "by_conf": {"60-69": {"win_pct": 42.0, "n": 12}, "70-79": {"win_pct": 44.0, "n": 18},
                         "80+": {"win_pct": 47.0, "n": 11}}, "enough": True}
    p = dict(direction="SELL", conf=72, sl_usd=15, tp_usd=40, why="rejection at 4100 supply")
    sl, tp = sl_tp_prices("SELL", 4100.0, 15, 40)
    m = build_signal_message("XAUUSD.stp", p, 4100.0, sl, tp, stats)
    assert "Model conviction: 72%" in m and CONVICTION_QUALIFIER in m, m
    assert "Confidence" not in m, m
    assert "all-in expectancy -0.04R" in m and "W/L/E 18/22/1" in m, m
    assert NO_EDGE_LINE in m, m
    o = build_outcome_message("XAUUSD.stp", dict(direction="SELL", entry=4100.0),
                              "LOSS", 4115.0, -1.1, "sl", stats, held_sec=3 * 3600 + 20 * 60)
    assert "❌ LOSS" in o and "outcome inferred from polled" in o and NO_EDGE_LINE in o, o
    assert "Held 3h20m" in o, o
    print("signalbot self-check OK — honesty strings present, no bare 'Confidence'\n---\n" + m)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    else:
        main()
