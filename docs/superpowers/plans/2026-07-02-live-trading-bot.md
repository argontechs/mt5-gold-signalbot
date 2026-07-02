# Live XAUUSD Trading Bot + Learning KB — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Live-trade XAUUSD.stp on STMarket #30157 (0.03 lots, $50/day cap, $200 equity kill-switch, 1 position) driven by the existing Claude-CLI predictor wrapped in a learning knowledge base.

**Architecture:** Approach A — evolve the existing `bot/` package. New pure modules `risk.py` (deterministic gates) and `kb.py` (journal→retrieval→prompt learning), a new `live_run.py` loop (path/login/env-pinned, magic 770427), tiny `notify.py` (Telegram extracted from signalbot), plus ops tools. Everything else (executor, journal, predictor, llm_budget, mt5read, pricing) is reused.

**Tech Stack:** Python 3 stdlib + existing deps only (pandas via mt5read, MetaTrader5 on VPS only). SQLite `bot_journal.db`. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-07-02-live-trading-bot-design.md` (read it first).

## Global Constraints

- Lots fixed **0.03**; daily loss cap **$50** (realized-today UTC + floating); equity kill-switch **$200** (manual re-enable only); max **1** open position; spread gate **60 pts**; SL bounds **$2–20**; TP bounds **$2–40**; base conf threshold **60**, ladder 70 (<45%) / 75 (<40%), recover to 60 at ≥50%.
- Live magic number **770427** (demo was 770426 — never mix).
- Live loop refuses to start unless ALL of: `LIVE_MT5_PATH` set, login == `LIVE_EXPECTED_LOGIN` (=30157), `trade_mode == REAL`, `LIVE_TRADING=YES`, `terminal_info().trade_allowed`.
- The signal bot's read-only surface must stay clean: `tools/no_order_code.sh` and `tools/check_readonly_imports.py` must pass after every task. `live_run`/`risk`/`kb` must NEVER be imported by `bot/signalbot.py`.
- Learning is advisory to the LLM + deterministic in gates: lessons text never changes a gate value.
- No `Date`/network in unit tests; all tests run on the Mac without MetaTrader5 installed (lazy imports, fakes).
- Run tests from the repo root with the venv: `python -m pytest tests/<file> -v` (imports are `bot.<module>`; repo root must be cwd).
- Commit after each task with the message given in the task.

## File Structure

| File | Responsibility |
|---|---|
| `bot/notify.py` (create) | `send_telegram(text)` — env read at call time, console fallback. Order-free. |
| `bot/signalbot.py` (modify) | Re-import `send_telegram` from `bot.notify` (delete local copy). |
| `bot/journal.py` (modify) | `_migrate_trades()` (account_login), `ensure_kb_tables()`, `set_state/get_state`, `open_trade(account_login=)`, `stats(account_login=)`. |
| `bot/risk.py` (create) | Constants + `check_gates(...)` + `dynamic_conf_min(...)`. Pure, no imports beyond stdlib. |
| `bot/kb.py` (create) | Feature capture, R grading, per-row scoring, aggregates, similar-setup retrieval, lessons store/distill, `kb_block()`. No MT5 import. |
| `bot/predictor.py` (modify) | `_build_prompt/predict/guarded_predict` accept `kb_block=""`. |
| `bot/llm_budget.py` (modify) | `"live"` caller gets the demo-side (privileged) budget path. |
| `bot/live_run.py` (create) | Startup guards, decision path, poll path, main loop, `--selftest`. |
| `tools/enable_live.py` (create) | View/set/clear kill flag. |
| `tools/preflight_live.py` (create) | No-LLM go/no-go check on the VPS. |
| `tools/no_order_code.sh` (modify) | Add `bot/notify.py` to the default scanned surface. |
| `docs/deploy-checklist.md` (modify) | Live-bot deploy section. |
| Tests (create) | `tests/test_notify.py`, `tests/test_journal_live.py`, `tests/test_risk.py`, `tests/test_budget_live.py`, `tests/test_kb.py`, `tests/test_kb_block.py`, `tests/test_predictor_kb.py`, `tests/test_live_run.py`. |

---

### Task 1: `bot/notify.py` — extract Telegram sender

**Files:**
- Create: `bot/notify.py`
- Modify: `bot/signalbot.py` (replace `send_telegram` definition), `tools/no_order_code.sh` (scan list)
- Test: `tests/test_notify.py`

**Interfaces:**
- Consumes: nothing new.
- Produces: `notify.send_telegram(text: str) -> None` — reads `TELEGRAM_TOKEN`/`TELEGRAM_CHAT_ID` from env AT CALL TIME; prints `"[notify] (Telegram not set) ->\n" + text` when unconfigured; never raises; never logs the token.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_notify.py
"""bot/notify.py — shared Telegram sender (order-free; used by signal bot AND live bot)."""
import urllib.request

from bot import notify


def test_unconfigured_prints_and_does_not_raise(monkeypatch, capsys):
    monkeypatch.delenv("TELEGRAM_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    notify.send_telegram("hello")
    out = capsys.readouterr().out
    assert "hello" in out and "(Telegram not set)" in out


def test_configured_posts_to_api_and_swallows_errors(monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "T-DO-NOT-USE")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    seen = {}

    def fake_urlopen(req, timeout=0):
        seen["url"] = req.full_url
        seen["data"] = req.data
        raise OSError("network down")  # must be swallowed

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    notify.send_telegram("msg")          # no raise
    assert "T-DO-NOT-USE" in seen["url"] and b"msg" in seen["data"]


def test_signalbot_reexports_notify_sender():
    import bot.signalbot as sb
    assert sb.send_telegram is notify.send_telegram
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_notify.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'bot.notify'`

- [ ] **Step 3: Implement `bot/notify.py`**

```python
"""Shared Telegram sender — order-free, env read at CALL time (testable, restart-free).

Used by BOTH the read-only signal bot and the live trading bot, so this module must never
import MT5/pandas/executor and never interpolate the token into logs or exceptions.
"""
import urllib.parse
import urllib.request
import logging
import os

log = logging.getLogger("notify")


def send_telegram(text):
    """Push to the user's Telegram bot; console fallback if unconfigured. Never raises."""
    token = os.environ.get("TELEGRAM_TOKEN", "")
    chat = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not (token and chat):
        print("[notify] (Telegram not set) ->\n" + text)
        return
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=15)
    except Exception as ex:
        log.warning("telegram send failed: %s", type(ex).__name__)  # no token, no text
```

- [ ] **Step 4: Point `bot/signalbot.py` at it**

In `bot/signalbot.py`, DELETE the whole `def send_telegram(text): ...` function (currently near line 208) and the now-unused module constants `TG_TOKEN`/`TG_CHAT` (lines ~100-101), and add near the other `bot.` imports at the top:

```python
from bot.notify import send_telegram  # shared, order-free (env read at call time)
```

Check first with `grep -n "TG_TOKEN\|TG_CHAT" bot/signalbot.py tests/*.py` — if any OTHER call sites or tests reference them, keep the constants and only replace the function. The `loop(..., send_fn=send_telegram, ...)` default keeps working since the name is still module-level.

- [ ] **Step 5: Add `bot/notify.py` to the read-only scan surface**

In `tools/no_order_code.sh`, in the default `FILES` candidate list, add one line after `"$REPO_ROOT/bot/signalbot.py" \`:

```bash
        "$REPO_ROOT/bot/notify.py" \
```

- [ ] **Step 6: Run tests + gates**

Run: `python -m pytest tests/test_notify.py tests/test_signal_messages.py tests/test_signal_loop.py tests/test_signal.py -v && bash tools/no_order_code.sh && python tools/check_readonly_imports.py`
Expected: all PASS; gate prints `no_order_code: OK` (7 files scanned) and `readonly import proof OK`.

- [ ] **Step 7: Commit**

```bash
git add bot/notify.py bot/signalbot.py tools/no_order_code.sh tests/test_notify.py
git commit -m "refactor: extract send_telegram into order-free bot/notify.py (shared by signal + live bots)"
```

---

### Task 2: journal migrations — `account_login`, KB tables, bot_state

**Files:**
- Modify: `bot/journal.py`
- Test: `tests/test_journal_live.py`

**Interfaces:**
- Consumes: existing `journal.connect/open_trade/stats`.
- Produces:
  - `connect()` also runs `_migrate_trades(con)`: adds `trades.account_login INTEGER`, backfills existing rows to `109093085` (demo era).
  - `ensure_kb_tables(con) -> con` — creates `decision_context`, `lessons`, `bot_state` (live bot only calls it; same opt-in pattern as `ensure_signals_table`).
  - `open_trade(con, pred_id, symbol, direction, lots, entry, sl, tp, ticket, ts=None, account_login=None) -> id`.
  - `stats(con, account_login=None)` — optional filter; `None` = all rows (existing behavior).
  - `set_state(con, key, value) -> None`, `get_state(con, key, default=None) -> str|default`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_journal_live.py
"""Live-bot journal extensions: account_login migration, KB tables, bot_state."""
from bot import journal


def _con():
    return journal.connect(":memory:")


def test_trades_migration_adds_and_backfills_account_login():
    con = _con()
    cols = {r[1] for r in con.execute("PRAGMA table_info(trades)").fetchall()}
    assert "account_login" in cols
    # a pre-existing row (simulating demo era) gets backfilled on re-migrate
    con.execute("INSERT INTO trades(pred_id,symbol,direction,lots,entry,sl,tp,ticket,ts_open,status)"
                " VALUES(1,'XAUUSD','BUY',0.03,4000,3995,4010,7,1.0,'open')")
    con.execute("UPDATE trades SET account_login=NULL")
    journal._migrate_trades(con)   # idempotent + backfills NULLs
    assert con.execute("SELECT account_login FROM trades").fetchone()[0] == 109093085
    journal._migrate_trades(con)   # second run: no error, no change
    assert con.execute("SELECT account_login FROM trades").fetchone()[0] == 109093085


def test_open_trade_records_account_login_and_stats_filters_on_it():
    con = _con()
    journal.open_trade(con, 1, "XAUUSD.stp", "BUY", 0.03, 4000, 3995, 4010, ticket=1,
                       ts=1.0, account_login=30157)
    journal.open_trade(con, 2, "XAUUSD.stp", "SELL", 0.03, 4000, 4005, 3990, ticket=2,
                       ts=1.0, account_login=109093085)
    journal.close_trade(con, 1, 4010, +30.0, ts=2.0)
    journal.close_trade(con, 2, 4005, -15.0, ts=2.0)
    assert journal.stats(con)["closed_trades"] == 2                       # unchanged default
    live = journal.stats(con, account_login=30157)
    assert live["closed_trades"] == 1 and live["total_pnl"] == 30.0


def test_kb_tables_optin_and_state_roundtrip():
    con = _con()
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "bot_state" not in names                     # NOT created by plain connect()
    journal.ensure_kb_tables(con)
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"decision_context", "lessons", "bot_state"} <= names
    assert journal.get_state(con, "kill_flag") is None
    assert journal.get_state(con, "kill_flag", "0") == "0"
    journal.set_state(con, "kill_flag", "1")
    journal.set_state(con, "kill_flag", "2")            # upsert
    assert journal.get_state(con, "kill_flag") == "2"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_journal_live.py -v`
Expected: FAIL — `account_login` missing / `AttributeError: _migrate_trades`

- [ ] **Step 3: Implement in `bot/journal.py`**

Add below `_migrate_predictions`:

```python
DEMO_LOGIN_BACKFILL = 109093085  # pre-live rows are all from the demo account


def _migrate_trades(con):
    """Idempotent: ensure trades.account_login exists; backfill NULLs as the demo login.
    Live rows write 30157 via open_trade(account_login=...). Same guarded-ALTER pattern
    as _migrate_predictions."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(trades)").fetchall()}
    if "account_login" not in cols:
        con.execute("ALTER TABLE trades ADD COLUMN account_login INTEGER")
    con.execute("UPDATE trades SET account_login=? WHERE account_login IS NULL",
                (DEMO_LOGIN_BACKFILL,))
    con.commit()
```

Call it from `connect()` right after `_migrate_predictions(con)`:

```python
    _migrate_trades(con)        # add account_login to pre-existing trades tables
```

Add the KB schema + opt-in creator + state helpers (below `ensure_signals_table`):

```python
KB_SCHEMA = """
CREATE TABLE IF NOT EXISTS decision_context (
    id INTEGER PRIMARY KEY, pred_id INTEGER, ts REAL,
    rsi REAL, adx REAL, atr REAL, ema_spread REAL,
    hour_utc INTEGER, dow INTEGER, spread_pts REAL, price REAL,
    kb_block TEXT);
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY, ts REAL, version INTEGER, text TEXT, n_closed_at INTEGER);
CREATE TABLE IF NOT EXISTS bot_state (key TEXT PRIMARY KEY, value TEXT);
"""


def ensure_kb_tables(con):
    """Live-bot-only tables (KB + persistent state), opt-in like ensure_signals_table
    so the signal bot's signals.db never grows them."""
    con.executescript(KB_SCHEMA)
    con.commit()
    return con


def set_state(con, key, value):
    con.execute("INSERT INTO bot_state(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    con.commit()


def get_state(con, key, default=None):
    row = con.execute("SELECT value FROM bot_state WHERE key=?", (key,)).fetchone()
    return row[0] if row else default
```

Extend `open_trade` (add keyword, keep positional compat):

```python
def open_trade(con, pred_id, symbol, direction, lots, entry, sl, tp, ticket, ts=None,
               account_login=None):
    cur = con.execute(
        "INSERT INTO trades(pred_id,symbol,direction,lots,entry,sl,tp,ticket,ts_open,status,"
        "account_login) VALUES(?,?,?,?,?,?,?,?,?,'open',?)",
        (pred_id, symbol, direction, lots, entry, sl, tp, ticket, ts or time.time(),
         account_login))
    con.commit()
    return cur.lastrowid
```

Extend `stats` (default behavior unchanged):

```python
def stats(con, account_login=None):
    where, args = "", ()
    if account_login is not None:
        where, args = " AND account_login=?", (account_login,)
    rows = con.execute("SELECT pnl,ts_close FROM trades WHERE status='closed'" + where +
                       " ORDER BY ts_close", args).fetchall()
    ...
    open_n = con.execute("SELECT COUNT(*) FROM trades WHERE status='open'" + where,
                         args).fetchone()[0]
```

(only the two SELECTs change; the body between them stays as-is).

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_journal_live.py tests/test_journal_signals.py -v && python bot/journal.py`
Expected: all PASS + `journal self-check OK`

- [ ] **Step 5: Commit**

```bash
git add bot/journal.py tests/test_journal_live.py
git commit -m "feat(journal): account_login column+backfill, opt-in KB tables, bot_state helpers"
```

---

### Task 3: `bot/risk.py` — deterministic gates + dynamic confidence threshold

**Files:**
- Create: `bot/risk.py`
- Test: `tests/test_risk.py`

**Interfaces:**
- Consumes: nothing (pure stdlib).
- Produces:
  - Constants: `LOTS=0.03`, `DAILY_CAP_USD=50.0`, `EQUITY_FLOOR_USD=200.0`, `MAX_POSITIONS=1`, `SPREAD_MAX_PTS=60`, `SL_MIN=2.0`, `SL_MAX=20.0`, `TP_MIN=2.0`, `TP_MAX=40.0`, `BASE_CONF=60`.
  - `check_gates(*, kill_flag, equity, realized_today, floating, open_positions, spread_pts, call, conf_min) -> tuple[bool, str]` — first failing gate wins, reason string is machine-greppable.
  - `dynamic_conf_min(hit_rate, prev=BASE_CONF) -> int` — `None`→`BASE_CONF`; `<0.40`→75; `<0.45`→70; `>=0.50`→60; 0.45–0.50 hysteresis → `prev`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_risk.py
"""Deterministic pre-trade gates — the primary safety system of the live bot."""
import pytest

from bot import risk

GOOD_CALL = {"direction": "BUY", "conf": 65.0, "sl_usd": 5.0, "tp_usd": 10.0, "why": "x"}


def _gates(**over):
    base = dict(kill_flag=False, equity=390.0, realized_today=0.0, floating=0.0,
                open_positions=0, spread_pts=38.0, call=dict(GOOD_CALL), conf_min=60)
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
    (dict(spread_pts=61.0), "spread"),
    (dict(call=None), "no_call"),
    (dict(call={**GOOD_CALL, "direction": "NONE"}), "no_call"),
    (dict(call={**GOOD_CALL, "conf": 59.0}), "conf<60"),
    (dict(call={**GOOD_CALL, "sl_usd": 1.0}), "sl_bounds"),
    (dict(call={**GOOD_CALL, "sl_usd": 21.0}), "sl_bounds"),
    (dict(call={**GOOD_CALL, "tp_usd": 1.0}), "tp_bounds"),
    (dict(call={**GOOD_CALL, "tp_usd": 41.0}), "tp_bounds"),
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
    assert _gates(spread_pts=60.0)[0]                           # spread <= 60 ok
    assert _gates(call={**GOOD_CALL, "sl_usd": 2.0, "tp_usd": 40.0})[0]


def test_dynamic_conf_min_ladder_and_hysteresis():
    assert risk.dynamic_conf_min(None) == 60          # not enough data -> base
    assert risk.dynamic_conf_min(0.39) == 75
    assert risk.dynamic_conf_min(0.44) == 70
    assert risk.dynamic_conf_min(0.50) == 60
    assert risk.dynamic_conf_min(0.47, prev=70) == 70  # hysteresis band holds prev
    assert risk.dynamic_conf_min(0.47, prev=75) == 75
    assert risk.dynamic_conf_min(0.47, prev=60) == 60
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_risk.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'bot.risk'`

- [ ] **Step 3: Implement `bot/risk.py`**

```python
"""Deterministic pre-trade gates for the LIVE bot (spec §4). Pure stdlib, no MT5.

These gates are the primary safety system: the LLM (and its lessons) is advisory ONLY —
nothing in this module reads LLM output except the call sanity gate, and no lesson text
can alter a constant. First failing gate wins; every rejection reason is journaled upstream.
"""

LOTS = 0.03
DAILY_CAP_USD = 50.0
EQUITY_FLOOR_USD = 200.0
MAX_POSITIONS = 1
SPREAD_MAX_PTS = 60
SL_MIN, SL_MAX = 2.0, 20.0
TP_MIN, TP_MAX = 2.0, 40.0
BASE_CONF = 60


def check_gates(*, kill_flag, equity, realized_today, floating, open_positions,
                spread_pts, call, conf_min):
    """Ordered gates (spec §4). Returns (ok, reason). `call` is the predictor dict or None."""
    if kill_flag:
        return False, "kill_flag"
    if equity < EQUITY_FLOOR_USD:
        return False, "equity_floor"
    if realized_today + floating <= -DAILY_CAP_USD:
        return False, "daily_cap"
    if open_positions >= MAX_POSITIONS:
        return False, "max_positions"
    if spread_pts > SPREAD_MAX_PTS:
        return False, "spread"
    if not call or call.get("direction") not in ("BUY", "SELL"):
        return False, "no_call"
    if call["conf"] < conf_min:
        return False, f"conf<{conf_min}"
    if not (SL_MIN <= call["sl_usd"] <= SL_MAX):
        return False, "sl_bounds"
    if not (TP_MIN <= call["tp_usd"] <= TP_MAX):
        return False, "tp_bounds"
    return True, "ok"


def dynamic_conf_min(hit_rate, prev=BASE_CONF):
    """Self-throttle (spec §4): rolling last-20 scored hit-rate -> required confidence.
    None (insufficient scored sample) -> BASE_CONF. 0.45-0.50 is a hysteresis band that
    holds the previous threshold so the gate doesn't flap around 45%."""
    if hit_rate is None:
        return BASE_CONF
    if hit_rate < 0.40:
        return 75
    if hit_rate < 0.45:
        return 70
    if hit_rate >= 0.50:
        return BASE_CONF
    return prev


if __name__ == "__main__":  # runnable self-check
    ok, r = check_gates(kill_flag=False, equity=390, realized_today=0, floating=0,
                        open_positions=0, spread_pts=38,
                        call={"direction": "BUY", "conf": 65, "sl_usd": 5, "tp_usd": 10},
                        conf_min=60)
    assert (ok, r) == (True, "ok"), (ok, r)
    assert check_gates(kill_flag=True, equity=390, realized_today=0, floating=0,
                       open_positions=0, spread_pts=38, call=None, conf_min=60)[1] == "kill_flag"
    assert dynamic_conf_min(0.39) == 75 and dynamic_conf_min(None) == 60
    print("risk self-check OK")
```

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_risk.py -v && python bot/risk.py`
Expected: all PASS + `risk self-check OK`

- [ ] **Step 5: Commit**

```bash
git add bot/risk.py tests/test_risk.py
git commit -m "feat: bot/risk.py — deterministic live-trade gates + dynamic confidence ladder"
```

---

### Task 4: `llm_budget` — "live" is a privileged caller

**Files:**
- Modify: `bot/llm_budget.py` (the `acquire` method)
- Test: `tests/test_budget_live.py`

**Interfaces:**
- Consumes: existing `Budget`.
- Produces: `budget.acquire("live")` behaves exactly like `acquire("demo")` (may draw the demo reserve; only dev headroom protected; not subject to the signal daily cap).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_budget_live.py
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_budget_live.py -v`
Expected: FAIL — "live" currently takes the signal path (`grants == b.signal_window_cap()` or daily-cap deny).

- [ ] **Step 3: Implement**

In `bot/llm_budget.py`, `acquire()`, change one line:

```python
        demo = (caller in ("demo", "live"))   # the live bot replaced the demo bot (spec §2)
```

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_budget_live.py -v && python bot/test_llm_budget.py`
Expected: PASS (and the existing budget self-test still passes)

- [ ] **Step 5: Commit**

```bash
git add bot/llm_budget.py tests/test_budget_live.py
git commit -m "feat(budget): 'live' caller takes the demo-side (privileged) budget path"
```

---

### Task 5: `bot/kb.py` core — capture, grading, per-row scoring, hit-rate

**Files:**
- Create: `bot/kb.py`
- Test: `tests/test_kb.py`

**Interfaces:**
- Consumes: `journal.ensure_kb_tables/get_state/set_state`, `score_predictions.score_predictions`.
- Produces (used by Task 6 and live_run):
  - `features_from(df, spread_pts, now_ts) -> dict` — keys `rsi, adx, atr, ema_spread, hour_utc, dow, spread_pts, price` from the LAST row of a `recent_df` frame.
  - `capture(con, pred_id, feats, kb_block="", ts=None) -> int` — insert into `decision_context`.
  - `grade_r(pnl, sl_usd, lots) -> float|None` — `pnl / (sl_usd * 100 * lots)`; None if `sl_usd`/`lots` falsy.
  - `scored_rows(con, bars, limit=200) -> list[dict]` — newest-first rows `{ts, direction, conf, hour_utc, hit}` for predictions scoreable against `bars` (same semantics as `score_predictions`, row-level). `bars` = iterable of `{'ts','close'}` dicts.
  - `recent_hit_rate(con, bars, n=20) -> float|None` — hit fraction over the newest `n` scored rows; None if fewer than `n`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_kb.py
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
    ts = 1751444000.0                       # 2026-07-02 08:53 UTC (a Thursday)
    f = kb.features_from(_df(), spread_pts=38.0, now_ts=ts)
    assert f["rsi"] == 60.0 and f["adx"] == 30.0 and f["atr"] == 5.0
    assert f["ema_spread"] == 2.0 and f["price"] == 4001.0 and f["spread_pts"] == 38.0
    assert f["hour_utc"] == 8 and f["dow"] == 3


def test_capture_roundtrip():
    con = _con()
    f = kb.features_from(_df(), 38.0, 1751444000.0)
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_kb.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'bot.kb'`

- [ ] **Step 3: Implement `bot/kb.py` (core half)**

```python
"""Learning knowledge base (spec §5). SQLite + stdlib only — NO MetaTrader5 import.

The KB provably changes behavior from experience in exactly three sanctioned ways:
1. retrieval of similar past setups + honest aggregates INTO the LLM prompt (advisory),
2. versioned LLM-distilled lessons INTO the prompt (advisory),
3. the rolling scored hit-rate that drives risk.dynamic_conf_min (deterministic).
Nothing here mutates gate constants.
"""
import time
from datetime import datetime, timezone

from bot.score_predictions import score_predictions

FEATURE_KEYS = ("rsi", "adx", "atr", "ema_spread", "hour_utc", "dow", "spread_pts", "price")


def features_from(df, spread_pts, now_ts):
    """Numeric decision-time context from the LAST row of a mt5read.recent_df frame."""
    r = df.iloc[-1]
    dt = datetime.fromtimestamp(float(now_ts), tz=timezone.utc)
    return {
        "rsi": float(r["rsi"]), "adx": float(r["adx"]), "atr": float(r["atr"]),
        "ema_spread": float(r["ema_fast"] - r["ema_slow"]),
        "hour_utc": dt.hour, "dow": dt.weekday(),
        "spread_pts": float(spread_pts), "price": float(r["Close"]),
    }


def capture(con, pred_id, feats, kb_block="", ts=None):
    cur = con.execute(
        "INSERT INTO decision_context(pred_id,ts,rsi,adx,atr,ema_spread,hour_utc,dow,"
        "spread_pts,price,kb_block) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (pred_id, ts or time.time(), feats["rsi"], feats["adx"], feats["atr"],
         feats["ema_spread"], feats["hour_utc"], feats["dow"], feats["spread_pts"],
         feats["price"], kb_block))
    con.commit()
    return cur.lastrowid


def grade_r(pnl, sl_usd, lots):
    """R-multiple: realized pnl over planned risk. 1 lot gold = 100 oz -> $100 per $1 move."""
    risk_usd = (sl_usd or 0) * 100 * (lots or 0)
    return round(pnl / risk_usd, 2) if risk_usd else None


def scored_rows(con, bars, limit=200):
    """Row-level honest scoring (newest first): one dict per prediction that is scoreable
    against `bars` (same join semantics as score_predictions, applied per row)."""
    rows = con.execute(
        "SELECT ts, direction, conf, ref_price, ref_ts FROM predictions "
        "ORDER BY COALESCE(ref_ts, ts) DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for ts, direction, conf, ref_price, ref_ts in rows:
        rep = score_predictions(
            [{"direction": direction, "conf": conf, "ref_price": ref_price,
              "ref_ts": ref_ts}], bars, horizon_bars=1)
        if rep["n"] == 1:
            dt = datetime.fromtimestamp(float(ref_ts), tz=timezone.utc)
            out.append({"ts": ref_ts, "direction": direction, "conf": conf,
                        "hour_utc": dt.hour, "hit": rep["hits"] == 1})
    return out


def recent_hit_rate(con, bars, n=20):
    """Hit fraction over the newest n scored predictions; None below the sample floor
    (drives risk.dynamic_conf_min — None deliberately maps to the BASE threshold)."""
    rows = scored_rows(con, bars, limit=max(n * 3, 60))[:n]
    if len(rows) < n:
        return None
    return sum(1 for r in rows if r["hit"]) / n
```

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_kb.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add bot/kb.py tests/test_kb.py
git commit -m "feat: bot/kb.py core — decision capture, R grading, row-level scoring, rolling hit-rate"
```

---

### Task 6: `bot/kb.py` retrieval — similar setups, aggregates, lessons, prompt block

**Files:**
- Modify: `bot/kb.py` (append)
- Test: `tests/test_kb_block.py`

**Interfaces:**
- Consumes: Task 5 functions, `journal.get_state/set_state`.
- Produces (used by live_run):
  - `similar_setups(con, feats, k=5) -> list[str]` — formatted lines, nearest first (z-normalized Euclidean over `rsi, adx, atr, ema_spread, spread_pts` + hour sin/cos).
  - `aggregates(con, bars) -> list[str]` — last-20 hit-rate, by-direction, by-session, closed-trade expectancy split live/demo.
  - `latest_lessons(con) -> str|None`, `add_lessons(con, text, n_closed, ts=None) -> int` (auto-increment version).
  - `should_distill(con, every=10) -> bool`, `distill(con, run_cli, timeout=300) -> str|None` (`run_cli(prompt, timeout) -> str` injectable; production wiring passes a `claude -p` runner).
  - `kb_block(con, feats, bars) -> str` — the full prompt block, ends with the judge-on-merits line.
  - `SESSIONS = ((0, 8, "Asia"), (8, 16, "London"), (16, 24, "NY"))`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_kb_block.py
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_kb_block.py -v`
Expected: FAIL — `AttributeError: module 'bot.kb' has no attribute 'similar_setups'`

- [ ] **Step 3: Append to `bot/kb.py`**

```python
import math

SESSIONS = ((0, 8, "Asia"), (8, 16, "London"), (16, 24, "NY"))
_SIM_KEYS = ("rsi", "adx", "atr", "ema_spread", "spread_pts")  # + hour sin/cos below


def _session(hour_utc):
    for lo, hi, name in SESSIONS:
        if lo <= hour_utc < hi:
            return name
    return "?"


def _vec(feats):
    h = 2 * math.pi * feats["hour_utc"] / 24.0
    return [float(feats[k]) for k in _SIM_KEYS] + [math.sin(h), math.cos(h)]


def similar_setups(con, feats, k=5):
    """Nearest k past decisions by z-normalized Euclidean distance, with graded outcomes.
    Plain Python over SQLite rows — at this scale (<=1000s of rows) k-NN needs no index."""
    rows = con.execute(
        "SELECT dc.ts, dc.rsi, dc.adx, dc.atr, dc.ema_spread, dc.hour_utc, dc.spread_pts,"
        " p.direction, p.conf, p.sl_usd, t.pnl, t.lots, t.account_login, t.status"
        " FROM decision_context dc JOIN predictions p ON p.id = dc.pred_id"
        " LEFT JOIN trades t ON t.pred_id = dc.pred_id"
        " WHERE p.direction IN ('BUY','SELL')").fetchall()
    if not rows:
        return []
    cands = []
    for (ts, rsi, adx, atr, es, hour, spr, direction, conf, sl_usd,
         pnl, lots, acct, status) in rows:
        f = {"rsi": rsi, "adx": adx, "atr": atr, "ema_spread": es, "hour_utc": hour or 0,
             "spread_pts": spr}
        cands.append((_vec(f), ts, direction, conf, sl_usd, pnl, lots, acct, status))
    dims = len(cands[0][0])
    mean = [sum(c[0][d] for c in cands) / len(cands) for d in range(dims)]
    sd = [max((sum((c[0][d] - mean[d]) ** 2 for c in cands) / len(cands)) ** 0.5, 1e-9)
          for d in range(dims)]
    q = _vec(feats)

    def dist(v):
        return sum(((v[d] - q[d]) / sd[d]) ** 2 for d in range(dims))

    cands.sort(key=lambda c: dist(c[0]))
    lines = []
    for _, ts, direction, conf, sl_usd, pnl, lots, acct, status in cands[:k]:
        when = datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
        if pnl is not None and status == "closed":
            r = grade_r(pnl, sl_usd, lots)
            outcome = f"{r:+.1f}R" if r is not None else f"pnl {pnl:+.2f}"
            tag = "[live]" if acct == 30157 else "[demo]"
        else:
            outcome, tag = "no trade (skipped/gated)", ""
        lines.append(f"- {when} {direction} conf{conf:.0f} -> {outcome} {tag}".rstrip())
    return lines


def aggregates(con, bars):
    """Honest rolling self-stats shown to the LLM (spec §5). Never implies edge."""
    rows = scored_rows(con, bars, limit=200)
    lines = []
    last = rows[:20]
    if last:
        hits = sum(1 for r in last if r["hit"])
        lines.append(f"- last {len(last)} directional calls: {hits}/{len(last)} correct "
                     f"({hits / len(last) * 100:.0f}%)")
    for direction in ("BUY", "SELL"):
        d = [r for r in rows if r["direction"] == direction]
        if d:
            lines.append(f"- {direction}: {sum(1 for r in d if r['hit'])}/{len(d)} correct")
    by_sess = {}
    for r in rows:
        by_sess.setdefault(_session(r["hour_utc"]), []).append(r["hit"])
    for name, hs in sorted(by_sess.items()):
        lines.append(f"- {name} session: {sum(hs)}/{len(hs)} correct")
    for label, acct in (("live", 30157), ("demo", 109093085)):
        t = con.execute(
            "SELECT COUNT(*), COALESCE(SUM(pnl),0) FROM trades "
            "WHERE status='closed' AND account_login=?", (acct,)).fetchone()
        if t[0]:
            lines.append(f"- {label} closed trades: {t[0]}, total pnl ${t[1]:+.2f}")
    return lines


# ---- lessons ------------------------------------------------------------------------------
DISTILL_PROMPT = (
    "You are reviewing your own gold-trading journal below. Each line is one past decision "
    "with its market context and graded outcome (R multiples; negative = loss; 'no trade' = "
    "skipped). Write AT MOST 10 short bullet lessons about WHEN your calls tend to win or "
    "lose (sessions, indicator ranges, directions, regimes). Be specific, cite counts from "
    "the data. Output only the bullets.\n\nJOURNAL:\n")


def latest_lessons(con):
    row = con.execute("SELECT text FROM lessons ORDER BY version DESC LIMIT 1").fetchone()
    return row[0] if row else None


def add_lessons(con, text, n_closed, ts=None):
    v = (con.execute("SELECT COALESCE(MAX(version),0) FROM lessons").fetchone()[0] or 0) + 1
    con.execute("INSERT INTO lessons(ts,version,text,n_closed_at) VALUES(?,?,?,?)",
                (ts or time.time(), v, text, n_closed))
    con.commit()
    return v


def _closed_count(con):
    return con.execute("SELECT COUNT(*) FROM trades WHERE status='closed'").fetchone()[0]


def should_distill(con, every=10):
    """True when `every` NEW closed trades exist since the last lessons version."""
    n = _closed_count(con)
    last = con.execute(
        "SELECT COALESCE(MAX(n_closed_at),0) FROM lessons").fetchone()[0] or 0
    return n > 0 and (n - last) >= every


def journal_dump(con, limit=100):
    rows = con.execute(
        "SELECT dc.ts, dc.rsi, dc.adx, dc.atr, dc.hour_utc, p.direction, p.conf, p.sl_usd,"
        " t.pnl, t.lots, t.status FROM decision_context dc"
        " JOIN predictions p ON p.id = dc.pred_id"
        " LEFT JOIN trades t ON t.pred_id = dc.pred_id"
        " ORDER BY dc.ts DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for ts, rsi, adx, atr, hour, direction, conf, sl_usd, pnl, lots, status in rows:
        when = datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%m-%d %H:%M")
        if pnl is not None and status == "closed":
            r = grade_r(pnl, sl_usd, lots)
            res = f"{r:+.1f}R" if r is not None else f"pnl{pnl:+.1f}"
        else:
            res = "no trade"
        out.append(f"{when}UTC {_session(hour or 0)} {direction} conf{conf:.0f} "
                   f"rsi{rsi:.0f} adx{adx:.0f} atr{atr:.1f} -> {res}")
    return "\n".join(out)


def distill(con, run_cli, timeout=300):
    """One extra LLM call summarizing the journal into lessons. Advisory only (spec §5):
    the stored text feeds prompts, never gates. Caller is responsible for budget.acquire."""
    out = (run_cli(DISTILL_PROMPT + journal_dump(con), timeout) or "").strip()
    if not out:
        return None
    add_lessons(con, out[:4000], _closed_count(con))
    return out


def kb_block(con, feats, bars):
    """The full learning block appended to the predictor prompt (spec §5)."""
    lines = ["YOUR TRACK RECORD (real, from your own journal):"]
    lines += aggregates(con, bars) or ["- no scored history yet"]
    sim = similar_setups(con, feats)
    if sim:
        lines.append("Similar past setups (nearest first):")
        lines += sim
    lessons = latest_lessons(con)
    if lessons:
        lines.append("Latest lessons (self-derived):")
        lines.append(lessons)
    lines.append("History is context; judge the current setup on its own merits.")
    return "\n".join(lines)
```

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_kb.py tests/test_kb_block.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add bot/kb.py tests/test_kb_block.py
git commit -m "feat(kb): similar-setup retrieval, honest aggregates, versioned lessons, prompt block"
```

---

### Task 7: predictor accepts the KB block

**Files:**
- Modify: `bot/predictor.py` (`_build_prompt`, `predict`, `guarded_predict`)
- Test: `tests/test_predictor_kb.py`

**Interfaces:**
- Consumes: nothing new.
- Produces: `_build_prompt(snapshot, kb_block="")`, `predict(snapshot, timeout=180, kb_block="")`, `guarded_predict(snapshot, timeout=180, kb_block="")` — empty block keeps the prompt byte-identical to today.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_predictor_kb.py
"""KB block injection into the predictor prompt (spec §5) — advisory, position-stable."""
import subprocess

from bot import predictor


def test_empty_block_keeps_prompt_identical():
    assert predictor._build_prompt("SNAP") == predictor._build_prompt("SNAP", kb_block="")


def test_block_lands_between_snapshot_and_instruction():
    p = predictor._build_prompt("SNAP", kb_block="YOUR TRACK RECORD: x")
    assert "SNAP" in p and "YOUR TRACK RECORD: x" in p
    assert p.index("SNAP") < p.index("YOUR TRACK RECORD") < p.index("Predict the next")


def test_guarded_predict_passes_block_through(monkeypatch):
    seen = {}

    class _Done:
        returncode, stderr = 0, ""
        stdout = '{"dir":"NONE","conf":10,"sl_usd":0,"tp_usd":0,"why":"flat"}'

    def fake_run(cmd, **kw):
        seen["prompt"] = cmd[-1]
        return _Done()

    monkeypatch.setattr(subprocess, "run", fake_run)
    predictor.guarded_predict("SNAP", kb_block="TRACK-RECORD-MARKER")
    assert "TRACK-RECORD-MARKER" in seen["prompt"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_predictor_kb.py -v`
Expected: FAIL — `TypeError: _build_prompt() got an unexpected keyword argument 'kb_block'`

- [ ] **Step 3: Implement**

In `bot/predictor.py` replace `_build_prompt` and thread the kwarg:

```python
def _build_prompt(snapshot, kb_block=""):
    mid = f"\n\n{kb_block}" if kb_block else ""
    return (f"You are an expert forex trader. {KB}\n\n{snapshot}{mid}\n\n"
            "Predict the next ~24 hours. Reply with ONLY one JSON object, no other text:\n"
            '{"dir":"BUY"|"SELL"|"NONE","conf":0-100,"sl_usd":number,"tp_usd":number,"why":"one short sentence"}')
```

In `predict(snapshot, timeout=180, kb_block="")` and `guarded_predict(snapshot, timeout=180, kb_block="")`: change both signatures and both `_build_prompt(snapshot)` call sites to `_build_prompt(snapshot, kb_block)`.

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_predictor_kb.py -v && python bot/predictor.py`
Expected: PASS + both predictor self-checks OK

- [ ] **Step 5: Commit**

```bash
git add bot/predictor.py tests/test_predictor_kb.py
git commit -m "feat(predictor): optional kb_block injected between snapshot and instruction"
```

---

### Task 8: `bot/live_run.py` — startup guards, decision path, loop

**Files:**
- Create: `bot/live_run.py`
- Test: `tests/test_live_run.py`

**Interfaces:**
- Consumes: `risk`, `kb`, `journal`, `notify.send_telegram`, `executor.place_order/sync_closed`, `predictor.build_snapshot/guarded_predict/PredictorUnavailable`, `mt5read.recent_df/resolve_symbol` (lazy), `pricing.sl_tp_prices`, `llm_budget.default_budget`.
- Produces:
  - `MAGIC = 770427`, `LIVE_LOGIN = 30157` (int of `LIVE_EXPECTED_LOGIN`).
  - `startup_checks(mt5, env) -> str` — returns resolved symbol or raises `SystemExit` (pure-testable with fakes).
  - `realized_today(con, login, now_ts) -> float`, `floating_pnl(mt5, sym) -> float`, `open_positions(mt5, sym) -> int`.
  - `decide_and_trade(mt5, con, sym, df, budget, send, run_predict) -> str` — one bar's full decision path; returns the outcome tag (`"traded"`, `"gate:<reason>"`, `"no_call"`, `"budget"`, `"cooldown"`, `"unavailable"`).
  - `poll_maintenance(mt5, con, sym, send, run_cli) -> None` — close-sync + grading + kill-switch + distillation.
  - `main()` — the loop; `--selftest` runs guard checks with fakes, no MT5.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_live_run.py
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_live_run.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'bot.live_run'`

- [ ] **Step 3: Implement `bot/live_run.py`**

```python
"""LIVE trading loop (spec §6) — real money, so every start is triple-gated:
pinned terminal path + pinned login + explicit LIVE_TRADING=YES + REAL account + AutoTrading.

Decision path per new closed H1 bar:
  budget -> snapshot + KB block -> guarded_predict -> journal+capture -> risk gates ->
  place_order(0.03, magic 770427) -> journal(account_login=30157) -> Telegram.
Maintenance every poll: close-sync + R grading + kill-switch + daily cap + lessons distillation.
The LLM is advisory; bot/risk.py gates are the authority. Run ON THE VPS.
"""
import os
import subprocess
import sys
import time

from bot import journal, kb, risk
from bot.notify import send_telegram
from bot.predictor import (PredictorUnavailable, build_snapshot, claude_cmd,
                           guarded_predict)

SYMBOL_PREFERRED = "XAUUSD"
MAGIC = 770427                      # live magic — demo was 770426, never mix
POLL_SEC = 60
LLM_COOLDOWN_BASE, LLM_COOLDOWN_MAX = 60.0, 1800.0


def _env(env=None):
    e = env if env is not None else os.environ
    return (e.get("LIVE_MT5_PATH", ""), e.get("LIVE_EXPECTED_LOGIN", ""),
            e.get("LIVE_TRADING", ""))


def startup_checks(mt5, env=None):
    """All-or-nothing startup guards (spec §6). Returns the resolved symbol."""
    path, login, flag = _env(env)
    if not path:
        raise SystemExit("REFUSING TO START: LIVE_MT5_PATH is not set (must pin the terminal).")
    if not login:
        raise SystemExit("REFUSING TO START: LIVE_EXPECTED_LOGIN is not set.")
    if flag != "YES":
        raise SystemExit("REFUSING TO START: LIVE_TRADING must be exactly 'YES'.")
    if not mt5.initialize(path=path):
        raise SystemExit(f"initialize({path}) failed: terminal not reachable")
    acct = mt5.account_info()
    if str(acct.login) != login.strip():
        raise SystemExit(f"REFUSING TO START: connected account #{acct.login} != "
                         f"LIVE_EXPECTED_LOGIN {login}.")
    if acct.trade_mode != mt5.ACCOUNT_TRADE_MODE_REAL:
        raise SystemExit(f"REFUSING TO START: account #{acct.login} is not a REAL account.")
    if not mt5.terminal_info().trade_allowed:
        raise SystemExit("REFUSING TO START: AutoTrading is OFF in the terminal — enable it "
                         "(toolbar button + Options > Expert Advisors).")
    from bot.mt5read import resolve_symbol      # lazy: pandas-heavy
    sym = resolve_symbol(mt5, SYMBOL_PREFERRED)
    if not mt5.symbol_select(sym, True):
        raise SystemExit(f"symbol_select({sym}) failed")
    return sym


def live_login(env=None):
    return int(_env(env)[1] or 0)


def realized_today(con, login, now_ts):
    day_start = (int(now_ts) // 86_400) * 86_400          # UTC midnight
    return con.execute(
        "SELECT COALESCE(SUM(pnl),0) FROM trades WHERE status='closed' "
        "AND account_login=? AND ts_close>=?", (login, day_start)).fetchone()[0]


def open_positions(mt5, sym):
    return sum(1 for p in (mt5.positions_get(symbol=sym) or []) if p.magic == MAGIC)


def floating_pnl(mt5, sym):
    return sum(p.profit for p in (mt5.positions_get(symbol=sym) or []) if p.magic == MAGIC)


def spread_points(mt5, sym):
    info, tick = mt5.symbol_info(sym), mt5.symbol_info_tick(sym)
    if not info or not tick or not getattr(info, "point", 0):
        return 10_000.0                                    # unreadable -> fail the gate
    return (tick.ask - tick.bid) / info.point


def _bars_for_scoring(df):
    return [{"ts": ix.timestamp(), "close": float(c)} for ix, c in df["Close"].items()]


def check_kill_switch(mt5, con, send=send_telegram):
    """Equity floor (spec §4 gate 2). Sets the persistent flag ONCE; manual re-enable only
    (tools/enable_live.py). The open position, if any, rides its broker-side SL/TP."""
    eq = mt5.account_info().equity
    if eq < risk.EQUITY_FLOOR_USD and journal.get_state(con, "kill_flag") != "1":
        journal.set_state(con, "kill_flag", "1")
        journal.set_state(con, "kill_reason", f"equity {eq:.2f} < {risk.EQUITY_FLOOR_USD}")
        send(f"🛑 KILL SWITCH: equity ${eq:.2f} < ${risk.EQUITY_FLOOR_USD:.0f}. "
             f"No new trades until you run tools/enable_live.py clear.")


def decide_and_trade(mt5, con, sym, df, budget, send=send_telegram,
                     run_predict=guarded_predict, place=None):
    """One closed bar's full decision path. Returns an outcome tag (journaled upstream)."""
    from bot import executor                                # lazy: order code
    place = place or executor.place_order
    now = time.time()

    cooldown = float(journal.get_state(con, "llm_cooldown_until", "0"))
    if now < cooldown:
        return "cooldown"
    if not budget.acquire("live"):
        return "budget"

    snap, price = build_snapshot(df)
    feats = kb.features_from(df, spread_points(mt5, sym), now)
    bars = _bars_for_scoring(df)
    block = kb.kb_block(con, feats, bars)
    try:
        call = run_predict(snap, kb_block=block)
    except PredictorUnavailable as ex:
        fails = int(journal.get_state(con, "llm_fails", "0")) + 1
        journal.set_state(con, "llm_fails", fails)
        journal.set_state(con, "llm_cooldown_until",
                          now + min(LLM_COOLDOWN_BASE * 2 ** fails, LLM_COOLDOWN_MAX))
        if fails >= 3:
            send(f"⚠ predictor unavailable x{fails}: {ex}")
        return "unavailable"
    journal.set_state(con, "llm_fails", "0")

    pid = journal.log_prediction(
        con, call["direction"] if call else "NONE", call["conf"] if call else 0,
        call["sl_usd"] if call else 0, call["tp_usd"] if call else 0,
        call["why"] if call else "", snap, ref_price=price, ref_ts=now)
    kb.capture(con, pid, feats, kb_block=block, ts=now)
    if not call or call["direction"] not in ("BUY", "SELL"):
        return "no_call"

    prev_conf = int(journal.get_state(con, "conf_min", str(risk.BASE_CONF)))
    conf_min = risk.dynamic_conf_min(kb.recent_hit_rate(con, bars), prev=prev_conf)
    journal.set_state(con, "conf_min", conf_min)

    login = live_login()
    ok, reason = risk.check_gates(
        kill_flag=journal.get_state(con, "kill_flag") == "1",
        equity=mt5.account_info().equity,
        realized_today=realized_today(con, login, now),
        floating=floating_pnl(mt5, sym),
        open_positions=open_positions(mt5, sym),
        spread_pts=spread_points(mt5, sym),
        call=call, conf_min=conf_min)
    if not ok:
        print(f"[live] gate rejected: {reason} ({call['direction']} conf{call['conf']:.0f})")
        if reason == "daily_cap" and journal.get_state(con, "daily_cap_day") != str(int(now // 86_400)):
            journal.set_state(con, "daily_cap_day", int(now // 86_400))
            send(f"⏸ daily loss cap ${risk.DAILY_CAP_USD:.0f} hit — no new trades until "
                 f"next UTC day.")
        return f"gate:{reason}"

    ticket, entry = place(sym, call["direction"], risk.LOTS,
                          call["sl_usd"], call["tp_usd"], MAGIC)
    if not ticket:
        send(f"❌ LIVE order rejected: {entry}")
        return "gate:order_rejected"
    from bot.pricing import sl_tp_prices
    sl, tp = sl_tp_prices(call["direction"], entry, call["sl_usd"], call["tp_usd"])
    journal.open_trade(con, pid, sym, call["direction"], risk.LOTS, entry, sl, tp,
                       ticket, ts=now, account_login=login)
    send(f"📈 LIVE {call['direction']} {risk.LOTS} {sym} @ {entry:.2f} "
         f"SL {sl:.2f} TP {tp:.2f} (conf {call['conf']:.0f}≥{conf_min}) — {call['why'][:80]}")
    return "traded"


def _run_claude(prompt, timeout):
    try:
        return subprocess.run([claude_cmd(), "-p", prompt], capture_output=True,
                              text=True, timeout=timeout).stdout
    except Exception:
        return ""


def poll_maintenance(mt5, con, sym, send=send_telegram, run_cli=_run_claude, budget=None):
    """Every-poll upkeep: close-sync, grade + notify closed trades, kill switch, lessons."""
    from bot import executor
    before = {r[0] for r in con.execute(
        "SELECT ticket FROM trades WHERE status='open'").fetchall()}
    executor.sync_closed(con, journal, MAGIC, sym)
    for tk in before - {r[0] for r in con.execute(
            "SELECT ticket FROM trades WHERE status='open'").fetchall()}:
        row = con.execute(
            "SELECT t.pnl, t.lots, p.sl_usd FROM trades t LEFT JOIN predictions p "
            "ON p.id=t.pred_id WHERE t.ticket=?", (tk,)).fetchone()
        if row:
            r = kb.grade_r(row[0], row[2], row[1])
            s = journal.stats(con, account_login=live_login())
            send(f"{'✅' if row[0] > 0 else '❌'} LIVE closed #{tk}: ${row[0]:+.2f} "
                 f"({r:+.1f}R)\nlive so far: {s['closed_trades']} closed, "
                 f"${s['total_pnl']:+.2f}, win {s['win_rate']:.0f}%")
    check_kill_switch(mt5, con, send)
    if kb.should_distill(con) and (budget is None or budget.acquire("live")):
        if kb.distill(con, run_cli):
            send("🧠 lessons updated from the last 10 closed trades")


def main():
    import MetaTrader5 as mt5
    from bot.llm_budget import default_budget
    from bot.mt5read import recent_df

    sym = startup_checks(mt5)
    con = journal.connect()
    journal.ensure_kb_tables(con)
    budget = default_budget()
    send_telegram(f"🚀 LIVE bot started: #{live_login()} {sym}, {risk.LOTS} lots, "
                  f"daily cap ${risk.DAILY_CAP_USD:.0f}, floor ${risk.EQUITY_FLOOR_USD:.0f}, "
                  f"magic {MAGIC}")
    errors = 0
    while True:
        try:
            df = recent_df(mt5, sym)
            if df is not None:
                bar_ts = str(df.index[-1].timestamp())
                if journal.get_state(con, "last_bar_ts") != bar_ts:   # crash-safe dedup
                    journal.set_state(con, "last_bar_ts", bar_ts)
                    tag = decide_and_trade(mt5, con, sym, df, budget)
                    print(f"[live] {df.index[-1]} -> {tag}")
            poll_maintenance(mt5, con, sym, budget=budget)
            errors = 0
        except Exception as ex:
            errors += 1
            print("[live] loop error:", ex)
            if errors == 5:
                send_telegram(f"⚠ LIVE bot: 5 consecutive loop errors, last: {ex}")
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        # guard refusals with a stub mt5 — no MetaTrader5, no orders
        class _A:
            login, trade_mode, equity = 30157, 0, 390.0

        class _M:
            ACCOUNT_TRADE_MODE_REAL = 0

            def initialize(self, path=None):
                return True

            def account_info(self):
                return _A()

        env = {"LIVE_MT5_PATH": "", "LIVE_EXPECTED_LOGIN": "30157", "LIVE_TRADING": "YES"}
        try:
            startup_checks(_M(), env)
            raise AssertionError("must refuse empty LIVE_MT5_PATH")
        except SystemExit:
            pass
        env["LIVE_MT5_PATH"] = "x"
        env["LIVE_TRADING"] = "yes"                      # case-sensitive: must refuse
        try:
            startup_checks(_M(), env)
            raise AssertionError("must refuse LIVE_TRADING != 'YES'")
        except SystemExit:
            pass
        print("live_run guard self-check OK")
    else:
        main()
```

- [ ] **Step 4: Run tests + the full suite + gates**

Run: `python -m pytest tests/ -v --timeout=120 2>/dev/null || python -m pytest tests/ -v`
Then: `python bot/live_run.py --selftest && bash tools/no_order_code.sh && python tools/check_readonly_imports.py`
Expected: all PASS; `live_run guard self-check OK`; both gates green (live_run is NOT in the scanned read-only surface, and `import bot.signalbot` must still not pull `bot.executor`).

- [ ] **Step 5: Commit**

```bash
git add bot/live_run.py tests/test_live_run.py
git commit -m "feat: bot/live_run.py — triple-gated live loop with KB prompt, risk gates, kill switch"
```

---

### Task 9: ops tools — `enable_live.py` + `preflight_live.py`

**Files:**
- Create: `tools/enable_live.py`, `tools/preflight_live.py`

**Interfaces:**
- Consumes: `journal.connect/ensure_kb_tables/get_state/set_state`, `live_run.startup_checks/live_login`, `notify.send_telegram`, `executor.pick_filling`.
- Produces: CLI tools only; nothing imports them.

- [ ] **Step 1: Implement `tools/enable_live.py`**

```python
#!/usr/bin/env python3
"""Kill-flag control: python tools/enable_live.py [status|set <reason>|clear]
The kill switch is set automatically (equity floor) but ONLY cleared here — by a human."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bot import journal  # noqa: E402


def main(argv):
    con = journal.ensure_kb_tables(journal.connect())
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "status":
        flag = journal.get_state(con, "kill_flag", "0")
        print(f"kill_flag={flag}"
              + (f"  reason: {journal.get_state(con, 'kill_reason')}" if flag == "1" else ""))
    elif cmd == "set":
        journal.set_state(con, "kill_flag", "1")
        journal.set_state(con, "kill_reason", " ".join(argv[2:]) or "manual")
        print("kill_flag SET — live bot will not open new trades.")
    elif cmd == "clear":
        journal.set_state(con, "kill_flag", "0")
        print("kill_flag CLEARED — live bot may trade again. Be sure you reviewed the journal.")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
```

- [ ] **Step 2: Implement `tools/preflight_live.py`**

```python
#!/usr/bin/env python3
"""LIVE-bot preflight (run ON THE VPS, venv python). NO LLM call, NO order placed.
Every check prints PASS/FAIL; exits non-zero on any FAIL. Spec §7."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

CHECKS = []


def check(name, fn):
    try:
        detail = fn()
        CHECKS.append(True)
        print(f"PASS  {name}" + (f" — {detail}" if detail else ""))
    except Exception as ex:
        CHECKS.append(False)
        print(f"FAIL  {name} — {ex}")


def main():
    import MetaTrader5 as mt5
    from bot import journal
    from bot.executor import pick_filling
    from bot.live_run import startup_checks, live_login
    from bot.llm_budget import default_budget
    from bot.notify import send_telegram
    from bot.risk import LOTS

    sym_box = {}

    def _startup():
        sym_box["sym"] = startup_checks(mt5)   # env+path+login+REAL+AutoTrading+symbol
        return f"symbol {sym_box['sym']}, login {live_login()}"

    check("startup guards (env/terminal/login/REAL/AutoTrading/symbol)", _startup)

    def _filling():
        info = mt5.symbol_info(sym_box["sym"])
        return f"filling_mode={info.filling_mode} -> {pick_filling(info.filling_mode)}, " \
               f"spread={info.spread}pts, digits={info.digits}"

    check("symbol filling/spread", _filling)

    def _margin():
        tick = mt5.symbol_info_tick(sym_box["sym"])
        req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": sym_box["sym"],
               "volume": LOTS, "type": mt5.ORDER_TYPE_BUY, "price": tick.ask,
               "deviation": 20, "magic": 770427, "type_time": mt5.ORDER_TIME_GTC,
               "type_filling": mt5.ORDER_FILLING_IOC}
        chk = mt5.order_check(req)
        if chk is None:
            raise RuntimeError(f"order_check returned None ({mt5.last_error()})")
        if chk.retcode not in (0, getattr(mt5, "TRADE_RETCODE_DONE", 10009)):
            raise RuntimeError(f"retcode {chk.retcode}: {getattr(chk, 'comment', '')}")
        return f"margin ${chk.margin:.2f}, free after ${chk.margin_free:.2f}"

    check(f"order_check margin for {LOTS} lots (NO order sent)", _margin)

    def _db():
        con = journal.ensure_kb_tables(journal.connect())
        cols = {r[1] for r in con.execute("PRAGMA table_info(trades)").fetchall()}
        assert "account_login" in cols, "trades.account_login missing"
        return f"kill_flag={journal.get_state(con, 'kill_flag', '0')}"

    check("journal DB migrated + KB tables", _db)
    check("claude budget file", lambda: default_budget().describe())
    check("telegram ping", lambda: send_telegram("✅ live-bot preflight OK"))

    if not all(CHECKS):
        raise SystemExit(f"\nPREFLIGHT FAILED ({CHECKS.count(False)}/{len(CHECKS)} checks)")
    print(f"\nPREFLIGHT OK ({len(CHECKS)} checks) — safe to start bot/live_run.py")


if __name__ == "__main__":
    main()
```

- [ ] **Step 3: Smoke-test locally (guards only — no MT5 on the Mac)**

Run: `python tools/enable_live.py status && python tools/enable_live.py set testing && python tools/enable_live.py status && python tools/enable_live.py clear`
Expected: `kill_flag=0` → `SET` → `kill_flag=1 reason: testing` → `CLEARED`. (This writes `bot_journal.db` locally — acceptable; the VPS has its own copy.)
Then: `python -c "import ast; ast.parse(open('tools/preflight_live.py').read()); print('preflight parses OK')"`

- [ ] **Step 4: Commit**

```bash
git add tools/enable_live.py tools/preflight_live.py
git commit -m "feat(tools): live kill-flag control + no-LLM live preflight"
```

---

### Task 10: integration — full suite, gates, deploy checklist

**Files:**
- Modify: `docs/deploy-checklist.md`

- [ ] **Step 1: Run everything**

Run: `python -m pytest tests/ -q && python bot/risk.py && python bot/journal.py && python bot/predictor.py && python bot/executor.py && python bot/live_run.py --selftest && bash tools/no_order_code.sh && bash tools/no_order_code.sh --selftest && python tools/check_readonly_imports.py`
Expected: every command exits 0. If ANY existing test broke, fix before proceeding — do not skip.

- [ ] **Step 2: Append the live section to `docs/deploy-checklist.md`**

```markdown
## Live trading bot (spec: docs/superpowers/specs/2026-07-02-live-trading-bot-design.md)

Envelope (user-chosen): 0.03 lots · $50/day cap · $200 equity kill-switch · 1 position · magic 770427.

### One-time, by hand (on the VPS)
1. Stop the demo bot process / Task Scheduler entry (its terminal becomes the live one).
2. Default terminal `C:\Program Files\MetaTrader 5\terminal64.exe` → File → Login to Trade
   Account → **30157**, MASTER password, server STMarket-Live.
   (`C:\MT5-Live` stays on the investor password for the signal bot — do not touch.)
3. Enable AutoTrading (toolbar) + Tools → Options → Expert Advisors → allow algo trading.

### Deploy
4. `git pull` in the repo; activate the venv.
5. Set env (System or the runner script):
   `LIVE_MT5_PATH=C:\Program Files\MetaTrader 5\terminal64.exe`
   `LIVE_EXPECTED_LOGIN=30157`
   `LIVE_TRADING=YES`
   (existing `TELEGRAM_TOKEN` / `TELEGRAM_CHAT_ID` stay.)
6. `python tools\preflight_live.py` — must print `PREFLIGHT OK` (no LLM, no order).
7. First session SUPERVISED: `python -m bot.live_run` from the repo root, watch Telegram
   for the startup message and the first decision. Kill any time with Ctrl+C — open
   positions keep their broker-side SL/TP.
8. After a clean supervised session: add a Task Scheduler entry (At startup, repo root,
   venv python, `-m bot.live_run`).

### Controls
- Pause: `python tools\enable_live.py set "reason"` · Resume: `... clear` · Check: `... status`
- The $200 kill switch sets the same flag automatically and Telegrams you; it is NEVER
  auto-cleared.
```

- [ ] **Step 3: Final commit**

```bash
git add docs/deploy-checklist.md docs/superpowers/plans/2026-07-02-live-trading-bot.md
git commit -m "docs: live-bot deploy checklist + implementation plan"
```

---

## Plan Self-Review (done at write time)

- **Spec coverage:** §2 modules → Tasks 1/3/5/6/8/9; §3 DB → Task 2; §4 gates+ladder → Task 3 (order_check gate 7 lives in executor.place_order, exercised by preflight Task 9); §5 KB → Tasks 5/6/7; §6 loop → Task 8; §7 rollout → Tasks 9/10; §8 testing → every task + Task 10; §9 failure modes → Task 8 (`last_bar_ts`, cooldown, error alerts) + executor reuse (SL/TP atomic, deviation=20); §10 non-goals respected (no new deps, no auto-sizing, kill switch doesn't close positions).
- **Placeholders:** none — every step has full code or an exact command.
- **Type consistency:** `check_gates` kwargs match `decide_and_trade` call site; `kb.capture(con, pred_id, feats, kb_block, ts)` consistent across Tasks 5/6/8; `open_trade(..., account_login=)` consistent across Tasks 2/8; `run_predict(snap, kb_block=...)` matches Task 7's `guarded_predict` signature; `bars` dicts (`ts`/`close`) match `score_predictions._bar_ts`.
