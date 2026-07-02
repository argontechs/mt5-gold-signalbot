# Gold Signal Bot + Live-Account Dashboard — Specification (FINAL)

## Changes from review

Every BLOCKER and HIGH finding is resolved; every MEDIUM is resolved (all were cheap and safety/honesty-relevant). No LOW findings existed, so none were deferred.

- **[BLOCKER] Shared Claude budget** — added a single flock-style **shared token bucket** (`bot/llm_budget.py`, one file on the VPS) that **both** `claude -p` callers must acquire before invoking, sized to the plan's rolling-window **and** weekly caps with a **strict priority reserve for the demo bot** and headroom for interactive dev. The budget is **global (cross-symbol)**, denials **skip the look** (no claw-back retry), CLI throttle/refusal is distinguished from a genuine "no signal" and triggers **exponential LLM cooldown**. Re-derived the honest steady-state (near the 288/day ceiling, not 30–80) and named the plan tier (**recommend Max; Pro auto-raises `EVAL_SEC`**). (§4.1, §4.1a)
- **[BLOCKER] Expectancy accounting** — **mean-R over ALL fired signals (WIN+LOSS+EXPIRED)** is now the PRIMARY figure; `WIN/(WIN+LOSS)` is secondary and always shown beside it with one consistent W/L/E count set; EXPIRED mean-R reported separately; `n/a` until a minimum resolved sample. (§5.6, §8)
- **[BLOCKER] Confidence relabelled** — never shows a bare "Confidence %". Field is **"Model conviction (self-rated, uncalibrated — not a win probability)"** and a **confidence-bucketed hit-rate (60–69/70–79/80+)** is tracked and surfaced. (§4.4, §5.6, §8)
- **[HIGH] `market_open` clock bug** — liveness now detected by **tick.time advancing** (offset-agnostic) with a computed server offset, **debounced** (N consecutive stale reads + short re-confirm before the long idle); "all timestamps UTC" claim corrected; MT5 timestamps converted to UTC for display. (§4.6)
- **[HIGH] Terminal↔account binding** — **both** terminals pinned by explicit path (`DEMO_MT5_PATH`, `SIGNAL_MT5_PATH`); terminal B must be a **portable** install; **`SIGNAL_EXPECTED_LOGIN` asserted** at startup and after every reconnect (hard-exit on mismatch); snapshots refused until login+read-only confirmed. (§3, §4.8, §7.1)
- **[HIGH] Outcome resolution across bars** — tracks last-processed bar-open time and scans **max-High/min-Low over every bar since the last poll** (pessimistic order if both); reconnect/idle sleep **capped while ACTIVE**; disclosure aligned. (§4.2, §4.5, §5.5)
- **[HIGH] Silent failure vs quiet market** — bounded reconnect with **escalating Telegram alerts**, distinct **launched-but-not-logged-in** detection, **rotating-file logging**, startup ping + **daily health heartbeat**, Telegram validated at startup (`getMe` + test send). (§4.8, §7.7)
- **[HIGH] Windows supervision** — **forbids Session-0 service**; runs under **Task Scheduler "At log on"** of a dedicated **auto-logon** user in the **same interactive session** as the MT5 terminals; restart-on-failure + start-on-boot; "resumes after reboot and crash" is an **acceptance criterion**. (§9)
- **[HIGH] Windows config defaults** — one config mechanism (stdlib **`.env` loader** at process start) + startup log of which vars are SET; **`SIGNAL_DB` default is absolute** and the resolved path is logged; task "Start in" pinned. (§9, Appendix)
- **[HIGH] Dashboard store publicly readable** — snapshot stored **outside every web root** (`/var/lib/mt5dash/latest.json`), served **only** via authenticated `/api/snapshot`; explicit proxy `deny /data`; acceptance test. (§7.5)
- **[HIGH] Secrets hygiene** — real `.gitignore` mandated (`.env*`, `*.db`, `*.sqlite*`), **`git rm --cached bot_journal.db`**, pre-commit/CI secret scan; the false "already git-ignored" claim removed. (§7.2)
- **[HIGH] No-edge honesty on the surfaces** — a compact **no-edge line on every runtime footer** (new-signal, outcome, dashboard) and the **running scoreboard is attached to the NEW-signal message** with the same prominence as entry/SL/TP. (§5.6, §8)
- **[HIGH] Gross-R + tiny-SL** — every `r_mult` is **net of an estimated round-trip cost** (spread + commission), stated as such; **minimum-SL guard** `sl_usd >= max(k×ATR, spread_usd)` in the fire predicate. (§5.4, §5.5)
- **[MED] LLM blocks pushes/resolution** — loop reordered so **snapshot push + ACTIVE resolution run every `POLL_SEC` before any `predict()`**; predict runs off the critical path with a bounded timeout. (§4.9)
- **[MED] HMAC over raw body** — pusher signs the exact serialized bytes; receiver HMACs the **raw** body before parsing. (§7.3, §7.5)
- **[MED] Read-only guard fails open** — **fail-closed** (hard-exit) when `account_info()` is None or `trade_allowed` is True, behind an explicit `ALLOW_LIVE`-style opt-out; `trade_allowed` demoted to a labelled soft heuristic everywhere. (§4.8, §7.1)
- **[MED] Merge gate** — grep anchored to **call-sites**, run over the whole read-only surface, receiver asserted MT5-free; pure `sl_tp_prices` moved to **`bot/pricing.py`** so the read-only process never imports `bot.executor`. (§2, §7.1)
- **[MED] Cross-VPS STALE** — staleness computed from **`received_at`**; NTP required; replay window soft-fails; pusher checks HTTP status; LE chain trust ensured (`certifi`/`truststore`). (§7.3, §7.5)
- **[MED] `resolve_symbol` non-determinism** — default is exact **`XAUUSD.stp`**, USD-only fallback, resolved==expected asserted; rehydrate scans **all** active rows; fire path catches `IntegrityError`; `busy_timeout`+WAL set. (§4.7, §5.3, §6.2)
- **[MED] Cooldown restart re-fire** — startup reconstructs **COOLDOWN** and seeds `last_fired` from the most-recent resolved row. (§5.3)
- **[MED] Receiver hardening** — body cap enforced at the proxy **before** HMAC, Content-Type first, strict typed schema validation, HTML-escape + CSP, no secrets in logs/URLs. (§7.5)
- **[MED] Weekend-spanning EXPIRED** — expires at the **last in-session price/time** tagged `market_closed`, held-time capped at Friday close. (§4.6, §5.5)
- **[MED] "Direction accuracy directly recoverable"** — softened; a small **offline scorer** (`bot/score_predictions.py`) is specified and predictions are also logged on a **fixed cadence** for an unbiased sample. (§8)
- **[MED] Deploy runbook** — ordered, proxy-specific runbook with exact `/ingest` exemption block, hash one-liners, token rotation, and curl acceptance tests. (§7.8)

---

> Two deliverables sharing one live-account read on the ForexVPS: (1) a **read-only signal bot** that behaves like a Telegram signal group, and (2) a **private live-account dashboard** on `argontechs.dev`. Neither ever places an order. Neither claims an edge. Both self-report their real numbers honestly.

---

## 1. System overview & goals

The user trades gold (XAUUSD) manually on a **live STMarket account** and also runs an **existing demo trading bot** on a Windows **ForexVPS** (`38.48.127.70`, RDP 42014). This spec adds two things that reuse **one** live-account read:

1. **Signal bot** (`bot/signalbot.py`, revised) — a continuous monitor of the live gold chart that fires an occasional trade *idea* to the user's phone (via their own Telegram bot) when the LLM predictor is confident **and** the setup is genuinely new, then goes quiet and watches that idea to its outcome. It is **read-only** (investor login, server-enforced) and contains **no order code**. It is decision-support for the user's own manual trading — not an autotrader, not an oracle.

2. **Live-account dashboard** (on the second VPS behind `mt5.argontechs.dev`) — a private web page mirroring the user's **real** manual live-account performance: balance, equity, floating P&L, open positions, closed-trade history, realized P&L. It renders a JSON snapshot the ForexVPS **pushes** to it; it holds no MT5 code and no order code.

**One read, two uses.** Only Windows + MetaTrader5 can read the live account. The signal bot's live loop already reads it (investor login) on the ForexVPS. That same per-cycle read also feeds the dashboard snapshot pusher. There is exactly **one** MT5 connection to the live account, on the ForexVPS, read-only.

### Design goals

| Goal | How it's met |
|---|---|
| Continuous, group-like behavior | 60 s price heartbeat on the forming H1 bar; fire only on fresh, confident setups; quiet while a setup is live (§4). |
| Structurally incapable of trading | Investor (server read-only) login + zero order code + **fail-closed** `trade_allowed` guard (§7.1). |
| Polite to the shared Claude subscription | A **shared, file-locked token bucket** both `claude -p` callers respect, with a demo-bot reserve and dev headroom (§4.1). |
| Honest, not an oracle | Real self-computed **all-in expectancy** on every outcome; poll-inferred approximation disclosed; no-edge line on every surface (§8). |
| Private financial dashboard | Outbound-only HTTPS push with shared secret; authenticated page; store outside every web root (§7). |
| No new infrastructure | stdlib-only pusher; JSON-file store on the existing web box; reuse existing code and DB layer. |
| Survives reboots/crashes | Task Scheduler in the interactive session; on-disk state rehydration; explicit acceptance criteria (§5.3, §9). |

---

## 2. Non-goals (explicit) & the no-order-code merge gate

- **It never trades.** `bot/signalbot.py`, `bot/pusher.py`, `bot/snapshot.py`, and the dashboard receiver contain **no** live order calls. The signal bot imports only read/format helpers plus the pure pricing function.
- **Merge gate (fixed & widened).** The read-only surface (`bot/signalbot.py`, `bot/pusher.py`, `bot/snapshot.py`, `bot/pricing.py`, and the receiver) is scanned by a **call-site-anchored** grep so it does not match safety prose:

  ```
  grep -REn '\.order_send\(|order_check\(|place_order\(|sync_closed\(' \
       bot/signalbot.py bot/pusher.py bot/snapshot.py bot/pricing.py <receiver_dir>  # must return nothing
  ```

  Additionally, CI asserts the **receiver imports no MT5 at all** and that `bot/signalbot.py` **does not import `bot.executor`**. This is a pre-merge gate.
- **Structural separation.** The one pure helper the signal bot needs, `sl_tp_prices`, is **moved to `bot/pricing.py`** (order-free). `bot/executor.py` keeps `place_order`/`sync_closed` and re-exports `sl_tp_prices` from `bot/pricing.py` for the demo bot's backward compatibility. The read-only process **never imports `bot.executor`**.
- **It is not an oracle and claims no edge.** The LLM predictor tested at ~coin-flip (52.8% direction). Nothing tested on gold — indicators, ML, signal-following, LLM — showed a proven edge; the "Quantum Signal" group's calls backtested at **-138% of account net of spread**. This bot is transparent decision-support that scores itself honestly.
- **The dashboard is the user's own manual trading**, not the bot's performance. A record, not advice.
- **Outcome tracking is approximate, by design** (read-only ⇒ no broker SL/TP order; hit/miss is *inferred* from polled bar extremes). Disclosed on every outcome (§5, §8).
- **No autotuning, no position sizing, no multi-account switching.** Gold only, one symbol, one live account, read-only.

---

## 3. Architecture & data flow

Two physically separated MT5 terminals on the ForexVPS (one account per terminal), **both pinned by explicit path**, plus the dashboard on the second VPS. The Windows box **only makes outbound** connections; nothing inbound is exposed on the trading machine.

```
                              F O R E X V P S   (Windows Server, 38.48.127.70)
  ┌───────────────────────────────────────────────────────────────────────────────────────┐
  │   Terminal A  (DEMO_MT5_PATH, pinned)           Terminal B  (SIGNAL_MT5_PATH, PORTABLE)  │
  │   logged into DEMO (master pw)                  logged into LIVE, INVESTOR (read-only pw) │
  │        │ mt5.initialize(path=DEMO_MT5_PATH)          │ mt5.initialize(path=SIGNAL_MT5_PATH)│
  │        ▼   assert login == DEMO_EXPECTED_LOGIN       ▼  assert login == SIGNAL_EXPECTED_LOGIN
  │  ┌───────────────┐                          ┌────────────────────────────────────────┐  │
  │  │  demo bot     │        claude -p          │  signal bot  bot/signalbot.py          │  │
  │  │  bot/run.py   │──┐   (acquire budget)     │  (READ-ONLY · no order code)           │  │
  │  │  PLACES demo  │  │                         │  H1 forming-bar read (recent_df)       │  │
  │  └──────┬────────┘  ▼                         │  predict() ─ claude -p (budget-gated) ─┼──┐
  │         │     ┌──────────────────────────┐    │  fresh-setup state machine (§4/§5)     │  │
  │         │     │ SHARED TOKEN BUCKET       │◄───┤  account read: account_info /          │  │
  │         │     │ bot/llm_budget.py (flock) │    │   positions_get / history_deals_get    │  │
  │         │     │ demo reserve + dev headroom│   └───────┬──────────────────┬─────────────┘  │
  │         ▼     └──────────────────────────┘   signals.db (predictions +    │ snapshot dict  │
  │   bot_journal.db  (demo trades)              signals; separate ABSOLUTE    ▼                │
  │                                              path)             ┌────────────────────────┐  │
  │                                                                │ pusher  bot/pusher.py   │  │
  │   Telegram push (signal bot) ── outbound HTTPS ──► user's phone │ stdlib urllib + hmac    │  │
  │                                                                └───────────┬────────────┘  │
  └────────────────────────────────────────────────────────────────────────── │ ──────────────┘
                                          every ~45 s, OUTBOUND ONLY ─────────►│ HTTPS POST /ingest
                                                             raw body + X-Signature(HMAC) + X-Timestamp
                                                                               ▼
                            A R G O N T E C H S . D E V   (Linux, nginx/Caddy, existing web box)
  ┌───────────────────────────────────────────────────────────────────────────────────────┐
  │   mt5.argontechs.dev  (own vhost, TLS, HSTS)                                             │
  │   proxy: body-size cap + rate-limit BEFORE app;  deny /data;  /ingest auth EXEMPT of page │
  │                                                                                         │
  │   POST /ingest  ─[cap→Content-Type→raw-body HMAC→replay]→ atomic write                   │
  │        (token auth only)                       /var/lib/mt5dash/latest.json (+received_at)│
  │                                                       (OUTSIDE every static root)         │
  │   GET /            ─[user auth]─► private dark dashboard page                            │
  │   GET /api/snapshot─[user auth]─► serves latest.json (no-store) + staleness(received_at)  │
  └───────────────────────────────────────────────────────────────────────────────────────┘
```

Independence guarantees: the two terminals hold independent MT5 IPC sessions and write independent SQLite files (`bot_journal.db` vs an **absolute** `signals.db`). Both are **pinned by path** and **assert an expected login** at startup and after each reconnect, so a demo-bot restart can never latch onto the LIVE terminal and vice-versa. The **only** shared resource is the one Claude subscription; both callers pass through the **shared token bucket** (§4.1).

---

## 4. Component spec — continuous monitoring engine & loop

The signal bot is a **continuous monitor, not a scheduler**. The v1 draft's `if bar == last[s]: continue` gate collapses it to once-per-H1-close and **must be removed**. Reactivity is free: `recent_df(mt5, sym)` calls `copy_rates_from_pos(sym, TIMEFRAME_H1, 0, n)` where **position 0 is the current, still-forming bar**; its `Close` is the live price and updates every tick, and `build_snapshot(df)` frames every level as an offset from that live close — so the snapshot moves *within* the hour even though `df.index[-1]` (bar-open time) does not change until the next hour. **Never gate on the bar index.**

### 4.1 Two clocks + a shared, enforced budget

Conflating the price tick with the LLM call is the core v1 mistake. They are separate cadences:

| Clock | Env constant | Default | Cost | Purpose |
|---|---|---|---|---|
| **Price tick** | `SIGNAL_POLL_SEC` | 60 s | ~free (local MT5 read) | Outer loop. Refreshes forming-bar snapshot; while ACTIVE, the resolution cadence for SL/TP. |
| **LLM evaluation** | `SIGNAL_EVAL_SEC` | 300 s (Max) / 900 s (Pro) | 1 budgeted `claude -p` | Minimum spacing between LLM opinions **while HUNTING**. Never called while ACTIVE. |

**Honest steady-state (corrected).** Because fires are rare by design (52.8% direction, `CONF_MIN=60`), the machine sits in **HUNTING almost continuously**, and the material-change filter resets on every new H1 bar — so the honest steady state approaches the ceiling `3600/EVAL_SEC` per hour ≈ **288 calls/day at 300 s**, **not** 30–80. The per-symbol throttle would multiply this. Therefore the real bound is **not** `EVAL_SEC`; it is the shared budget bucket below. Recommended plan: **Max**. On **Pro**, `SIGNAL_EVAL_SEC` **auto-raises to 900 s** (set `SIGNAL_PLAN=pro`).

**Shared token bucket (`bot/llm_budget.py`), acquired by BOTH `claude -p` callers.**

- A single JSON state file at `SHARED_BUDGET_PATH` (default `C:\MT5-Shared\claude_budget.json`) guarded by a co-located lock file. Cross-process mutual exclusion uses **`msvcrt.locking`** on Windows (stdlib) — a small `with budget_lock():` context. (POSIX `flock` is the conceptual model; the Windows implementation uses `msvcrt`.)
- The bucket tracks usage against **both** the plan's **rolling 5-hour window** and its **weekly cap**, with two reserves:
  - **Demo-bot priority reserve** — a fixed slice (default 30 calls/day) that only the demo bot may draw from, so the signal bot can never starve the already-working hourly call.
  - **Interactive-dev headroom** — a fixed slice (default 15% of the window) never drawn by either bot, so the user's own Claude Code sessions keep working.
- **Global, not per-symbol.** One bucket bounds total automated draw across all symbols.
- API: `budget.acquire(caller: str, priority: str) -> bool`. Callers:
  - **Demo bot** (`bot/run.py`) calls `budget.acquire("demo", priority="high")` before its hourly `claude -p`; may use its reserve.
  - **Signal bot** calls `budget.acquire("signal", priority="normal")` before every HUNTING `predict()`.
- **Denials skip the look — no claw-back.** If `acquire()` returns False the signal bot **does not** retry at full cadence; it advances `last_eval_ts` as if it had spent a call, so it waits a full `EVAL_SEC` before trying again. This prevents the HUNTING branch from clawing at freed quota and blocking the demo bot.
- Example sizing on Max (tune to actual limits): signal-bot cap **≈150 calls/day**, demo reserve **30/day**, dev headroom **15%**. Startup logs the resolved caps and the current window usage.

**Interaction rule:** `predict()` is called **only** after `budget.acquire("signal", ...)` succeeds, **only** while HUNTING, and **never** while ACTIVE. A slow/throttled call cannot stall resolution or pushes (§4.9).

### 4.1a Distinguishing "no signal" from a throttle/refusal

`predict()` returns `None` for both a genuine "flat / no confident setup" **and** a CLI failure (rate-limit, refusal, timeout). These must not be conflated:

- `bot/predictor.py` gets a minimal augmentation: on a non-zero `claude` exit or a recognizable rate-limit/refusal in stderr it raises `PredictorUnavailable` (or returns a sentinel `{"error": "..."}`); a successful run that simply has no setup returns the normal `None`/`FLAT`.
- The signal bot wraps this in `guarded_predict()`:
  - genuine `None`/`FLAT` → normal quiet HUNTING;
  - `PredictorUnavailable` → increment a consecutive-failure counter, **log to the rotating file**, and enter **exponential LLM cooldown** (`llm_cooldown = min(llm_cooldown*2, 1800)` starting at `EVAL_SEC`), so quota recovers and the demo bot's call gets through. Reset the counter on the next success.
- After `LLM_FAIL_ALERT_N` (default 5) consecutive failures, send a **Telegram alert** (§7.7) — a broken predictor must not read as a quiet market.

### 4.2 Reading the live H1 forming bar (and prior bars for resolution)

```python
def forming_snapshot(mt5, sym):
    df = recent_df(mt5, sym)            # pos-0 forming bar included; indicators survive dropna
    if df is None or len(df) < 2:
        return None
    snap, price = build_snapshot(df)    # price == live forming-bar Close (predictor.py)
    atr  = float(df["atr"].iloc[-1])
    return df, snap, price, atr         # df retained so §4.5 can scan bars since last poll
```

Outcome detection (§4.5/§5.5) does **not** use only the forming bar's High/Low. It scans **every bar with open-time > the last-processed bar** (plus the live forming extremes), so a wick in a just-closed bar (`iloc[-2]`) is never missed.

### 4.3 Per-symbol state machine (three states)

Gold-only ⇒ effectively one instance for `XAUUSD.stp`. Exactly one state at any instant:

| State | Meaning | LLM called? | Can fire? |
|---|---|---|---|
| `HUNTING` | Flat, watching for a setup. | Yes — budget-gated (§4.1) + throttled + material-change gated (§4.4) | Yes, if the predicate holds |
| `ACTIVE` | A signal is live and unresolved. Quiet, watching price only. | **No** (primary cost bound + group-like behavior) | No |
| `COOLDOWN` | A signal just resolved. Refractory window. | No | No |

In-memory record per symbol (mirrored to `signals.db`, §5.3):

```python
S = {
  "state": "HUNTING",            # HUNTING | ACTIVE | COOLDOWN
  "last_eval_ts": 0.0,           # last time we spent (or were denied) an LLM slot
  "last_eval_px": None,          # price at that eval (material-change filter)
  "last_eval_bar": None,         # bar-open time at that eval
  "last_proc_bar": None,         # last bar-open time processed for outcome resolution (§4.5)
  "active": None,                # dict from the signals row when ACTIVE
  "last_fired": None,            # dict(dir, entry, ts) — cross-restart freshness/dedup (§4.7)
  "cooldown_until": 0.0,         # epoch; cleared early by a new H1 bar
  "llm_cooldown": 0.0,           # exponential backoff on predictor failure (§4.1a)
  "tick_hist": [],               # recent (server_time, price) for liveness (§4.6)
}
```

**Hard invariant: at most one ACTIVE signal per symbol**, enforced structurally by a SQLite **partial unique index** (§6).

### 4.4 A tick while HUNTING (budgeted, throttled, gated LLM)

```
if not market_open(mt5, sym):                 # §4.6 feed-based; no LLM, no fire
    return
now = time.time()
if now < S.llm_cooldown:            return     # §4.1a predictor-failure backoff
if now - S.last_eval_ts < EVAL_SEC: return     # LLM throttle
snap_tuple = forming_snapshot(...)
if snap_tuple is None:              return
df, snap, price, atr = snap_tuple
# material-change pre-filter: skip the LLM unless the tape actually moved this bar
if (S.last_eval_px is not None
        and abs(price - S.last_eval_px) < MATERIAL_ATR_FRAC * atr
        and df.index[-1] == S.last_eval_bar):
    return
if not budget.acquire("signal", priority="normal"):    # SHARED BUDGET (§4.1)
    S.last_eval_ts = now                       # treat denial as a spent slot — no claw-back
    return
S.last_eval_ts, S.last_eval_px, S.last_eval_bar = now, price, df.index[-1]

p = guarded_predict(snap)                       # the ONLY LLM call site (§4.1a)
if p is None or p is FLAT:          return
journal.log_prediction(con, p["direction"], p["conf"],
                       p["sl_usd"], p["tp_usd"], p["why"], snap)   # every prediction logged

spread_usd = current_spread_usd(mt5, sym)       # §5.4 min-SL guard input
fire = (p["direction"] in ("BUY", "SELL")
        and p["conf"] >= CONF_MIN               # 60, gate is >=
        and p["sl_usd"] >= max(MIN_SL_ATR_FRAC*atr, spread_usd)   # §5.4 min-SL guard
        and p["tp_usd"] > 0
        and is_fresh(S.last_fired, p, price, atr))                # §4.7
if fire:
    sl, tp = sl_tp_prices(p["direction"], price, p["sl_usd"], p["tp_usd"])  # bot/pricing.py
    try:
        sig_id = log_signal(con, p, sym, price, sl, tp)   # INSERT status='active' + COMMIT (§5.2)
    except sqlite3.IntegrityError:                # partial-index race → adopt existing active row
        S.active = load_active(con, sym); S.state = "ACTIVE"; return
    send_signal_message(sym, p, price, sl, tp, signal_stats(con))  # scoreboard + no-edge (§5.6)
    S.active = load_signal(con, sig_id)
    S.last_fired = dict(dir=p["direction"], entry=price, ts=now)
    S.last_proc_bar = df.index[-1]
    S.state = "ACTIVE"                            # go quiet
```

`MATERIAL_ATR_FRAC` default **0.15**; `CONF_MIN` **60** (`>=`); `MIN_SL_ATR_FRAC` default **0.5** (§5.4).

### 4.5 A tick while ACTIVE (no LLM, scans all bars since last poll)

```
if not market_open(mt5, sym):     # market closed → hold; do NOT infer on stale price (§4.6)
    return
snap_tuple = forming_snapshot(...)
if snap_tuple is None:            return
df, snap, price, atr = snap_tuple
a = S.active
# scan EVERY bar since last processed, plus the live forming extremes, in time order (§5.5)
seg  = df[df.index > S.last_proc_bar] if S.last_proc_bar is not None else df.iloc[-1:]
high = float(seg["High"].max())
low  = float(seg["Low"].min())
S.last_proc_bar = df.index[-1]
verdict = resolution(a, high=high, low=low, last=price, now=time.time(),
                     market_closed=False)                # §5.5, pure
if verdict is None:               return                  # stay ACTIVE, stay quiet
outcome, exit_px, reason = verdict
r_mult = net_r(a, exit_px, mt5, sym)                      # NET of spread+commission (§5.5)
resolve_signal(con, a.id, outcome, exit_px, r_mult, reason)   # UPDATE resolved + COMMIT
S.last_fired = dict(dir=a.direction, entry=a.entry, ts=a.ts_fired)  # keep cross-restart ref
S.state = "COOLDOWN"; S.cooldown_until = time.time() + COOLDOWN_SEC
send_outcome_message(sym, a, outcome, exit_px, r_mult, reason, signal_stats(con))  # §5.6/§8
S.active = None
```

**Optional early invalidation** — `FLIP_INVALIDATES` (env, default **off**). When on, ACTIVE keeps polling the LLM (drawing budget), and an opposite-direction prediction with `conf >= CONF_MIN` **and** `conf >= active.conf` resolves the live signal early as `EXPIRED (invalidated)` at current price. Off by default because it costs budget every quiet poll and makes the bot noisier. Canonical default: **flips are deferred** to the setup's own SL/TP/expiry.

### 4.6 Timezone, liveness & market-closed handling (offset-agnostic)

**Timestamp correction.** `mt5` tick/deal timestamps are **broker server time** (STMarket GMT+2/+3), **not** UTC; `recent_df` labelling them `utc=True` is a mislabel carried through the stack. The spec no longer claims "all timestamps are UTC." Rules:

- The bot's **own** clocks (`ts_fired`, `ts_resolved`, cooldowns, budget window) use `time.time()` (epoch, unambiguous).
- Broker-sourced times (tick.time, deal times) are treated as **server-time** and are only compared **against each other** for liveness, or **converted to UTC** (subtract the computed offset) before dashboard display.
- **Server offset** is computed once at startup: `offset = median(tick.time - time.time())` over a few fresh ticks, stored, and re-checked on reconnect.

**Liveness is detected by tick.time ADVANCING, not by wall-clock subtraction:**

```python
def market_open(mt5, sym, hist, stale_polls=STALE_POLLS):
    info = mt5.symbol_info(sym)
    if info is None or info.trade_mode == mt5.SYMBOL_TRADE_MODE_DISABLED:
        return False
    t = mt5.symbol_info_tick(sym)
    if t is None or t.time == 0:
        hist.append(("none", time.time())); 
    else:
        hist.append((t.time, time.time()))
    hist[:] = hist[-(stale_polls+1):]
    # OPEN iff the broker tick.time advanced within the last `stale_polls` reads
    times = [x for x in hist if x[0] != "none"]
    if len(times) < 2:
        return True                    # not enough history yet → assume open, re-confirm
    advanced = any(times[i][0] > times[i-1][0] for i in range(1, len(times)))
    return advanced
```

- **Debounced:** a single transient `tick=None` or a momentarily non-advancing read does **not** flip to closed; the market is treated closed only after `STALE_POLLS` (default **3**) consecutive non-advancing reads. Before committing to the long idle, do one short re-confirm read.
- When closed the loop: makes **no LLM call and fires nothing**; **does not resolve ACTIVE outcomes on stale price**; and **sleeps long** (`MARKET_IDLE_SEC`, default **900 s**). A single transient stale read therefore does **not** trigger a 15-minute pause of ACTIVE resolution (the debounce prevents it).
- **Weekend/horizon interaction (§5.5):** a signal whose 24 h horizon lapses while the market is detected closed is expired at the **last in-session price/time** (Friday close), tagged `market_closed` — never at a gapped Monday reopen.

### 4.7 Freshness / dedup

`ACTIVE` is the **primary** duplicate guard (one setup owns the symbol until it resolves; while ACTIVE no LLM is even called). `COOLDOWN` is the **time floor** — after a resolution the symbol stays in COOLDOWN until **a new H1 bar has formed OR `COOLDOWN_SEC` has elapsed, whichever first**. `is_fresh()` is the **secondary** guard for the first HUNTING tick after COOLDOWN clears:

```python
def is_fresh(last_fired, p, entry, atr):
    if last_fired is None:
        return True
    return (p["direction"] != last_fired["dir"]
            or abs(entry - last_fired["entry"]) > FRESH_ATR_FRAC * atr
            or (time.time() - last_fired["ts"]) > COOLDOWN_SEC)
```

Freshness is keyed on **ATR** (a stable per-look reference), **not** on the per-call `sl_usd` (which changes every call and would make the same level look "fresh"). `FRESH_ATR_FRAC` default **0.5**. The persisted `setup_key` column (§6) is audit/telemetry only (`f"{sym}:{dir}"` + ATR-bucketed entry) and does **not** drive the fire decision.

**Symbol resolution is deterministic (§config, MED-fix).** `SIGNAL_SYMBOLS` defaults to the exact live symbol **`XAUUSD.stp`**; the fallback in `resolve_symbol` is tightened to a **USD-quoted** gold match only, and startup **asserts `resolved == expected`** before entering the loop (hard-exit otherwise), so the bot can never silently monitor XAUEUR.

### 4.8 Graceful reconnect + read-only + identity assertion (fail-closed)

```python
def ensure_connected(mt5, path, expected_login):
    if (mt5.terminal_info() is not None
            and mt5.symbol_info_tick(SYM) is not None
            and mt5.account_info() is not None):
        return True
    mt5.shutdown()
    delay = 5
    attempts = 0
    while True:                                    # bounded-with-alerts, capped backoff 300 s
        attempts += 1
        if mt5.initialize(path=path):              # PINNED path; terminal B is PORTABLE
            acct = mt5.account_info()
            if acct is None:
                # launched-but-not-logged-in — distinct, alertable state (§7.7)
                alert_if_due("MT5 up but NOT logged in — saved-login required")
            else:
                if acct.login != expected_login:                       # HIGH-fix
                    fatal("login mismatch: attached to wrong account — refusing to run")
                if acct.trade_allowed and not ALLOW_LIVE_TRADE:         # MED-fix: FAIL CLOSED
                    fatal("trade_allowed==True (not an investor/read-only login) — refusing")
                for s in SYMS:
                    mt5.symbol_select(resolve_symbol(mt5, s), True)
                log(f"[signal] connected #{acct.login}  AutoTrading={'off' if not acct.trade_allowed else 'ON'} (soft check)")
                return True
            mt5.shutdown()
        if attempts % RECONNECT_ALERT_EVERY == 0:
            telegram_alert(f"[signal] MT5 unreachable for {attempts} attempts: {mt5.last_error()}")
        time.sleep(delay); delay = min(delay * 2, 300)
```

- **Fail-closed** (`fatal()` = `SystemExit`) when `account_info()` is None on the *initial* connect, when the login does not equal `SIGNAL_EXPECTED_LOGIN`, or when `trade_allowed` is True — unless an explicit `ALLOW_LIVE_TRADE` opt-out (mirroring `run.py`'s `ALLOW_LIVE`) is set. `trade_allowed==False` is a **soft heuristic** (AutoTrading off / disabled account / closed market can all report False); the real guarantee is the investor password + zero order code. Logs and the dashboard badge say "AutoTrading off (soft check) — read-only enforced by investor password," never "confirmed."
- **Do not push snapshots** until login **and** the read-only soft check are confirmed on the current handle.
- **Terminal B must be a portable install** (`/portable`, its own data dir at `C:\MT5-Live\`), so `initialize(path=...)` can never bind to the demo terminal's running instance.
- **`bot/run.py` and `bot/preflight.py` are updated** to pin the demo terminal by `DEMO_MT5_PATH` and assert `DEMO_EXPECTED_LOGIN`, so adding terminal B cannot make the demo bot latch onto the LIVE terminal.
- In-memory state (ACTIVE signal, cooldowns) is preserved across a reconnect; a full restart rehydrates from disk (§5.3).

### 4.9 Loop skeleton — snapshot & resolution never blocked by the LLM

```python
def main():
    load_dotenv_stdlib()                              # §9 config (one mechanism)
    log_config_present()                              # log WHICH vars are SET (not values)
    import MetaTrader5 as mt5
    ensure_connected(mt5, TERMINAL_PATH, SIGNAL_EXPECTED_LOGIN)   # §4.8 fail-closed
    validate_telegram_or_fallback()                   # §7.7 getMe + test send
    con = journal.connect(SIGNAL_DB)                  # absolute path; sets WAL + busy_timeout
    ensure_signals_table(con)                         # §6 partial unique index
    st  = {s: rehydrate(con, s) for s in SYMS}        # §5.3 ACTIVE + COOLDOWN recovery
    telegram_startup_ping(st)                         # §7.7
    last_push = last_health = 0.0
    while True:
        try:
            ensure_connected(mt5, TERMINAL_PATH, SIGNAL_EXPECTED_LOGIN)
            idle = True
            for sym in SYMS:
                if not market_open(mt5, sym, st[sym]["tick_hist"]):
                    continue
                idle = False
                # 1) OUTCOME RESOLUTION always runs first — never behind an LLM call
                if st[sym]["state"] == "ACTIVE":
                    tick_active(mt5, con, sym, st[sym])           # §4.5 (no LLM)
                elif st[sym]["state"] == "COOLDOWN":
                    if cooldown_cleared(mt5, sym, st[sym]):
                        st[sym]["state"] = "HUNTING"
            # 2) PUSH always runs every cycle, before any predict()
            if time.time() - last_push >= PUSH_INTERVAL_S and read_only_confirmed:
                try: pusher.push(build_account_snapshot(mt5))     # never raises into the loop
                except Exception as ex: log("[signal] push error (ignored):", ex)
                last_push = time.time()
            # 3) LLM (HUNTING) runs LAST, off the critical path (bounded timeout / worker)
            for sym in SYMS:
                if st[sym]["state"] == "HUNTING" and market_open(mt5, sym, st[sym]["tick_hist"]):
                    tick_flat(mt5, con, sym, st[sym])             # §4.4 (budget-gated LLM)
            # 4) health heartbeat
            if time.time() - last_health >= HEALTH_INTERVAL_S:
                emit_health(st, signal_stats(con)); last_health = time.time()
        except Exception as ex:
            log("[signal] loop error:", ex)                        # one tick never kills the bot
        time.sleep(MARKET_IDLE_SEC if idle else POLL_SEC)
```

Ordering guarantees (**MED-fix**): the **account snapshot push** and **ACTIVE outcome resolution** run **every `POLL_SEC`**, before any `predict()`. `predict()` runs with a bounded timeout (≤ `SIGNAL_PREDICT_TIMEOUT`, default 90 s; hard ceiling `timeout=180`); a slow HUNTING call cannot stall SL/TP detection or the push, so the dashboard does not flap to amber during healthy operation. **While a signal is ACTIVE, `MARKET_IDLE_SEC` is not used** and the loop stays at `POLL_SEC`, so resolution cadence never silently stretches to minutes.

---

## 5. Component spec — fresh-setup state machine, resolution, delivery & journaling

### 5.1 Scope & invariants

Per-symbol, three states (§4.3). Poll cadence `POLL_SEC` on the forming H1 bar so the machine reacts intra-hour. The signal bot uses its **own** DB (`SIGNAL_DB`, an **absolute** path, default `C:\MT5-Signal\signals.db`) via `journal.connect()` — never the demo bot's `bot_journal.db`. `connect()` sets `PRAGMA journal_mode=WAL` and `PRAGMA busy_timeout=5000`. Predictions are recorded with `journal.log_prediction()`. The state machine adds one table, `signals` (§6). **The `trades` table in `journal.SCHEMA` is left unused; `journal.open_trade`/`close_trade` are NOT called** — the signal bot is read-only with no broker ticket, so signal outcomes live only in `signals` (which also carries the one-active-per-symbol partial unique index).

### 5.2 Fire path — durable BEFORE notify

1. `sl, tp = sl_tp_prices(direction, entry, sl_usd, tp_usd)` (**`bot/pricing.py`**, pure).
2. `INSERT INTO signals(... status='active' ...)` and **`COMMIT`**.
3. **Then** notify.

If the process dies between (2) and (3) the setup is on disk and resumes ACTIVE on restart (at worst the "new signal" message is missed — never duplicated). On the partial-unique-index race, `IntegrityError` is caught and the existing active row is adopted into state (§4.4), so the bot never wedges into a permanent fire-retry deadlock.

### 5.3 Startup / restart recovery (ACTIVE **and** COOLDOWN)

Scan by status across **all** symbols (no symbol filter — resolution drift can't hide a row):

```
for each active row:   state[sym] = ACTIVE(rehydrate row); last_proc_bar = None
for each symbol with NO active row:
    r = most-recent resolved row for sym
    if r and now - r.ts_resolved < COOLDOWN_SEC:
        state[sym] = COOLDOWN; cooldown_until = r.ts_resolved + COOLDOWN_SEC
    else:
        state[sym] = HUNTING
    if r: last_fired = dict(dir=r.direction, entry=r.entry, ts=r.ts_fired)   # cross-restart ref
```

A restart therefore **never re-fires** a still-open signal (it's ACTIVE) **or a just-resolved one** (COOLDOWN reconstructed + `last_fired` seeded so `is_fresh()` has a reference), and **never loses** one (`ts_fired`/`horizon_sec` are absolute; a signal that expired while offline resolves `EXPIRED` on the first poll after restart). Do **not** re-notify on rehydrate.

### 5.4 Fire predicate (evaluated only while HUNTING)

```
state == HUNTING
AND p.direction in ('BUY','SELL')
AND p.conf >= CONF_MIN                                  # 60
AND p.sl_usd >= max(MIN_SL_ATR_FRAC*atr, spread_usd)    # min-SL guard (HIGH-fix)
AND p.tp_usd > 0
AND is_fresh(last_fired, p, entry, atr)                 # §4.7 (ATR-based)
```

The **minimum-SL guard** (`MIN_SL_ATR_FRAC` default **0.5**, and never below the current spread) rejects tiny-`sl_usd` calls that normal noise/spread would stop on the very next poll (manufactured near-instant losses). If the predicate fails the machine **stays quiet**.

### 5.5 Resolution — the pure `resolution()` function + net-R + weekend handling

Read-only ⇒ hit/miss is *inferred*. The caller feeds the **high and low since the last poll** (max-High/min-Low over every bar since `last_proc_bar` plus the live forming extremes, §4.5), **not** merely the last close — so a wick in a just-closed bar is caught. The both-barriers-in-one-interval ambiguity is broken **pessimistically** (SL first), matching the repo's triple-barrier convention. What remains unknowable is **order-of-touch within one interval** (resolved LOSS) and a wick fully between samples. Pure, side-effect-free, unit-testable:

```python
def resolution(sig, high, low, last, now, market_closed):
    """Returns None (stay ACTIVE) | ('LOSS', sig.sl, reason) | ('WIN', sig.tp, reason)
                | ('EXPIRED', price, reason). Pessimistic tie-break = LOSS."""
    if sig.direction == 'BUY':
        if low  <= sig.sl:  return ('LOSS', sig.sl, 'sl')     # checked FIRST → pessimistic
        if high >= sig.tp:  return ('WIN',  sig.tp, 'tp')
    else:  # SELL
        if high >= sig.sl:  return ('LOSS', sig.sl, 'sl')
        if low  <= sig.tp:  return ('WIN',  sig.tp, 'tp')
    if now - sig.ts_fired >= sig.horizon_sec:
        if market_closed:
            # weekend/holiday: expire at the LAST IN-SESSION price/time, not a gapped reopen
            return ('EXPIRED', sig.last_session_price, 'market_closed')
        return ('EXPIRED', last, 'horizon')
    return None
```

- **Weekend-spanning EXPIRED (MED-fix):** `tick_active` early-returns while closed, but when the horizon lapses during a detected-closed period the caller resolves EXPIRED using the **last in-session price/time** (carried on the signal as `last_session_price`/`last_session_ts`, updated each in-session poll), tags `reason='market_closed'`, and **caps held-time at the Friday close** — never the Monday gap.
- `horizon_sec` defaults to **86 400 s (~24 h)**, tied to the predictor's "next ~24 hours" prompt.

**Net-R booking (HIGH-fix).** Reported R is **net of an estimated round-trip cost**:

```
gross_move = (exit-entry) for BUY else (entry-exit)
cost_usd   = current_spread_usd(mt5,sym) + COMMISSION_USD_PER_LOT_RT   # entry+exit modelled
r_mult     = (gross_move - cost_usd) / sig.sl_usd
```

WIN ≈ `(+tp_usd - cost)/sl_usd` R; LOSS ≈ `-(1 + cost/sl_usd)` R; EXPIRED = net realized. Entry is `build_snapshot`'s Close (bid/mid) while a real fill is at ask, so gross R overstates realizable on exactly the axis (-138% net of spread) that flips gold strategies negative; every outcome message and `signal_stats` state that **R is net of an estimated round-trip cost and a real fill may still differ**. On a non-`None` result the caller: `UPDATE signals SET status='resolved', outcome, exit_price, r_mult, reason, ts_resolved` + **`COMMIT`** (releasing the partial-index slot), enters COOLDOWN, and sends the outcome notification.

### 5.6 Delivery & journaling

- **Telegram** via the user's own bot (`TELEGRAM_TOKEN`/`TELEGRAM_CHAT_ID`), stdlib `urllib`, **validated at startup** (`getMe` + one test send). On a non-empty-but-wrong chat/token the 400 is **caught and surfaced** (fall back to console + alert), not silently printed (§7.7). Fallback to console/log if unconfigured. The token is **never** interpolated into a logged URL or exception (MED-fix).
- **New-signal message** — direction, entry ≈ current price, SL price + $risk, TP price + $reward, R:R, **model conviction (relabelled, see below)**, one-line reasoning, **the running scoreboard**, and the **no-edge footer**. The scoreboard has the **same prominence as entry/SL/TP** (HIGH-fix — the user acts on this message):

```
🟡 SELL  XAUUSD.stp
Entry 4100.00   SL 4115.00 (−$15/0.1lot)   TP 4060.00 (+$40/0.1lot)   R:R 1:2.7
Model conviction 72% (self-rated, uncalibrated — NOT a win probability)
Why: rejection at 4100 supply, H1 momentum rolling over
── scoreboard (net of est. costs) ──
 41 fired · all-in expectancy −0.04R · W/L/E 18/22/1 · win 45% (of resolved)
 by conviction: 60-69 42% · 70-79 44% · 80+ 47%   (higher self-rating ≠ higher hit-rate)
⚠ This engine tested ~52.8% direction (coin-flip); no edge is proven —
  following such calls net of spread has historically lost money.
insight only, not advice · you decide
```

- **Outcome message** (breaks silence once) — outcome header (`✅ WIN` / `❌ LOSS` / `⌛ EXPIRED`), entry→exit, realized **net R**, hold time, the same scoreboard + no-edge line, plus the read-only approximation disclosure:

```
❌ LOSS  XAUUSD.stp (SELL)
Entry 4100.00 → exit 4115.00   −1.1R (net of est. costs)   Held 3h20m
── scoreboard (net of est. costs) ──
 42 fired · all-in expectancy −0.05R · W/L/E 18/23/1 · win 44% (of resolved)
— outcome inferred from polled bar High/Low (read-only; a wick between polls may
  be mis-ordered, resolved pessimistically as loss) · R is net of an ESTIMATED
  round-trip cost, a real fill may differ · this engine tested ~52.8% direction
  (coin-flip); no edge is proven · insight only, not advice · you decide
```

- **R is the primary unit** (unit-free). A per-lot $ figure may be shown as `r_mult × sl_usd × 100` but is display-only and never sizes anything.

**Confidence relabel + calibration (BLOCKER-fix).** The field is **never** a bare "Confidence N%". It reads **"Model conviction N% (self-rated, uncalibrated — NOT a win probability)"** and is always accompanied by the **confidence-bucketed hit-rate** (60–69 / 70–79 / 80+) so the user can see directly that higher self-rating does not buy a higher hit-rate.

**`signal_stats(con)` — all-in expectancy is PRIMARY, empty-safe, min-sample (BLOCKER-fix):**

```python
def signal_stats(con, min_resolved=MIN_RESOLVED_FOR_RATES):
    rows = con.execute("SELECT outcome, COUNT(*), COALESCE(AVG(r_mult),0) "
                       "FROM signals WHERE status='resolved' GROUP BY outcome").fetchall()
    c = {o: (n, r) for o, n, r in rows}
    win, loss, exp = (c.get('WIN',(0,0))[0], c.get('LOSS',(0,0))[0], c.get('EXPIRED',(0,0))[0])
    fired = win + loss + exp                      # ALL fired signals
    wl    = win + loss
    all_r = con.execute("SELECT AVG(r_mult) FROM signals WHERE status='resolved'").fetchone()[0]
    exp_r = con.execute("SELECT AVG(r_mult) FROM signals "
                        "WHERE status='resolved' AND outcome='EXPIRED'").fetchone()[0]
    enough = fired >= min_resolved
    return {
        "fired": fired, "win": win, "loss": loss, "expired": exp,
        "all_in_expectancy_r": round(all_r, 3) if (enough and all_r is not None) else None,  # PRIMARY
        "win_rate_of_resolved": round(win/wl*100, 1) if (enough and wl) else None,            # secondary
        "expired_r": round(exp_r, 3) if exp_r is not None else None,                          # separate
        "by_conf": conf_bucket_rates(con),        # 60-69 / 70-79 / 80+  (win% + n)
        "enough": enough,                          # else display 'n/a'
    }
```

The **all-in mean-R over WIN+LOSS+EXPIRED is the primary expectancy figure** (EXPIRED — where underwater-but-not-stopped signals land — is counted, so a net-losing book cannot render as profitable). `WIN/(WIN+LOSS)` is a labelled secondary line always shown beside it; EXPIRED mean-R is reported separately; one consistent W/L/E count set is used everywhere; rates show **`n/a`** until `MIN_RESOLVED_FOR_RATES` (default 10) resolved signals so single-sample rates aren't read as meaningful.

---

## 6. Data model

### 6.1 `signals.db` — predictions (existing schema, reused)

`journal.SCHEMA` creates `predictions(id, ts, direction, conf, sl_usd, tp_usd, reasoning, snapshot)`. Every LLM look is logged via `log_prediction()`. In addition, a prediction is logged on a **fixed cadence** (`PREDICTION_LOG_CADENCE`, e.g. once per H1 bar while HUNTING) so the direction-accuracy sample is **unbiased** (not only material-change ticks) — see §8. The `trades` table is created but **left empty** by the signal bot.

### 6.2 `signals.db` — the `signals` table (new)

```sql
CREATE TABLE IF NOT EXISTS signals (
    id                  INTEGER PRIMARY KEY,
    pred_id             INTEGER,              -- FK → predictions.id
    symbol              TEXT    NOT NULL,
    direction           TEXT    NOT NULL,     -- 'BUY' | 'SELL'
    entry               REAL    NOT NULL,     -- price at fire (~current price)
    sl                  REAL    NOT NULL,     -- absolute SL price (sl_tp_prices)
    tp                  REAL    NOT NULL,     -- absolute TP price (sl_tp_prices)
    sl_usd              REAL    NOT NULL,     -- $ distance
    tp_usd              REAL    NOT NULL,     -- $ distance
    conf                REAL    NOT NULL,
    why                 TEXT,
    setup_key           TEXT    NOT NULL,     -- audit/telemetry only (§4.7)
    ts_fired            REAL    NOT NULL,     -- epoch seconds (bot clock)
    horizon_sec         REAL    NOT NULL,     -- default 86400
    last_session_price  REAL,                 -- last in-session price (weekend EXPIRED, §5.5)
    last_session_ts     REAL,
    status              TEXT    NOT NULL DEFAULT 'active',   -- 'active' | 'resolved'
    outcome             TEXT,                 -- NULL | 'WIN' | 'LOSS' | 'EXPIRED'
    reason              TEXT,                 -- 'tp'|'sl'|'horizon'|'market_closed'|'invalidated'
    exit_price          REAL,
    r_mult              REAL,                 -- NET of estimated round-trip cost (§5.5)
    ts_resolved         REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_signals_one_active
    ON signals(symbol) WHERE status = 'active';
```

`connect()` sets `PRAGMA journal_mode=WAL` and `PRAGMA busy_timeout=5000`.

### 6.3 Account-snapshot JSON (ForexVPS → dashboard)

Built each push cycle from `account_info()` + `positions_get()` + `history_deals_get()` on terminal B. All broker timestamps are **converted to UTC** (server offset, §4.6) before serialization.

```jsonc
{
  "schema": 1,
  "timestamp": 1719816000,          // unix s UTC (server offset applied), read time on ForexVPS
  "push_interval_s": 45,            // display only; staleness uses receiver received_at (§7.5)
  "account": {
    "login": 1234567, "server": "STMarket-Live", "currency": "USD",
    "read_only_soft": true,         // trade_allowed==False — SOFT heuristic, labelled as such
    "balance": 10250.40, "equity": 10180.15,
    "margin": 220.00, "margin_free": 9960.15,
    "margin_level": 4627.3,         // percent, null if margin == 0
    "floating_pnl": -70.25,         // equity - balance
    "leverage": 100
  },
  "open_positions": [
    { "ticket": 55512345, "symbol": "XAUUSD.stp", "type": "buy", "volume": 0.10,
      "price_open": 2325.40, "price_current": 2324.70, "sl": 2318.00, "tp": 2340.00,
      "profit": -7.00, "swap": -0.35, "time_open": 1719800000 }
  ],
  "closed_deals": [
    { "deal_id": 44490011, "position_id": 55510000, "symbol": "XAUUSD.stp",
      "type": "sell", "volume": 0.10, "price": 2331.10, "profit": 18.50,
      "commission": -0.70, "swap": -0.20, "time_close": 1719790000 }
  ],
  "realized": { "window_days": 30, "realized_pnl": 342.15, "deal_count": 27 }
}
```

P&L math: gold 1 lot = 100 oz; the dashboard shows the **broker-reported** `profit` directly (reconstruction `(price_current-price_open)*volume*100` shown only as a check). `floating_pnl = equity - balance`. All money in account `currency`.

---

## 7. Security & privacy model

### 7.1 Layered no-trade guarantees (all must fail for money to move)

1. **Server-side read-only (investor login).** Terminal B is logged into LIVE with the **investor (read-only) password**; the broker server rejects every order regardless of client intent — the strongest guarantee.
2. **Zero order code + structural separation.** The read-only surface imports only `recent_df`, `resolve_symbol` (`bot/run.py`), `build_snapshot`, `predict` (`bot/predictor.py`), and the pure `sl_tp_prices` (**`bot/pricing.py`**) — **not** `bot.executor`. Call-site grep + import assertions in CI (§2).
3. **Fail-closed `trade_allowed` guard (soft heuristic).** After `initialize()`, `account_info() is None` or `trade_allowed == True` ⇒ **hard-exit** (unless `ALLOW_LIVE_TRADE` opt-out). `trade_allowed == False` is labelled "AutoTrading off (soft check)" everywhere, never "confirmed read-only."
4. **Expected-login assertion.** `acct.login == SIGNAL_EXPECTED_LOGIN` at startup and after every reconnect; mismatch ⇒ hard-exit (§4.8), so the dashboard can never mirror the wrong account.

### 7.2 Credential hygiene (real, not aspirational)

- **Investor password only, entered by hand** once in the MT5 UI; the process attaches purely **by executable path** (`SIGNAL_MT5_PATH`). No `mt5.login(user, password, server)` anywhere.
- **`.gitignore` (actual required contents).** The prior claim was false — the repo's `.gitignore` had only `.venv/, __pycache__/, *.pyc, data/, .pytest_cache/`, and `bot_journal.db` was **already tracked**. Required now:
  - Add `.env`, `.env.*`, `*.env`, `*.db`, `*.db-journal`, `*.db-wal`, `*.db-shm`, `*.sqlite*`.
  - Run `git rm --cached bot_journal.db` (and any other tracked DBs), commit the removal.
  - Add a **pre-commit / CI check** that fails if any tracked file matches those patterns or if `MT5_PUSH_TOKEN|TELEGRAM_TOKEN|DASH_PASS|SESSION_KEY` appears in the diff.
- All config via env vars; secrets never interpolated into logged URLs/headers/exceptions.

### 7.3 Push authentication (ForexVPS → dashboard)

- Shared secret `MT5_PUSH_TOKEN` (long random) in env on **both** boxes, never in git.
- **HMAC over the exact serialized bytes.** The pusher **serializes the body once**, computes `X-Signature: sha256=<hex> = HMAC-SHA256(secret, raw_bytes)`, sets `X-Timestamp`, and **sends those identical bytes**. The receiver **HMACs the raw body before any JSON parse** (`readRawBody` / `express.raw`), verifies with `timingSafeEqual`, then `JSON.parse`. This avoids the re-serialization mismatch that otherwise 401s every push.
- **Replay:** reject `|received_at - X-Timestamp| > 600 s` (**soft/wider** window; NTP required on both boxes, §7.5). A rejected-as-replay push is logged distinctly from an accepted one.
- **Minimum acceptable fallback:** `Authorization: Bearer <MT5_PUSH_TOKEN>` (constant-time compare), no replay protection.
- All transport **HTTPS**; the pusher targets `https://mt5.argontechs.dev/ingest`, **verifies the cert** (do not disable), and **ships a current trust chain** (`certifi` or `truststore`) so an older Windows Server missing ISRG X1 does not throw. The pusher **inspects the HTTP status** and logs/alerts on non-200; it is fire-and-forget with a ≈10 s timeout wrapped in try/except so a dead dashboard never stalls signal generation.

### 7.4 Dashboard privacy

Real financial data ⇒ authenticated, simplest-first:

1. **Reverse-proxy Basic Auth + HTTPS (recommended start).** Caddy `basic_auth` (bcrypt) / nginx `auth_basic`+`htpasswd`, scoped to `/`, `/dashboard`, `/api/*`. **`/ingest` is exempted** (its own token).
2. **App-level single-user session** (argon2/bcrypt hash in env; signed **HttpOnly, Secure, SameSite=Strict** cookie; unauth → `302 /login`).
3. **mTLS / client-cert** (phone-only) for maximum privacy — overkill unless desired.

Hard rules: **no anonymous read path to account data** (see §7.5 store location); `/ingest` reachable only with the shared secret and rate-limited; secrets in env/`.env` with restrictive perms; `X-Frame-Options: DENY` / CSP `frame-ancestors 'none'` + `default-src 'self'; script-src 'self'`; `Referrer-Policy: no-referrer`; HSTS; force `:80→:443`; app bound to `127.0.0.1` behind the proxy; constant-time comparison for all secret checks.

### 7.5 Receiver, store & staleness (argontechs.dev)

A small Node service or Nuxt/Nitro server route. Routes:

| Route | Method | Auth | Purpose |
|---|---|---|---|
| `/ingest` | POST | shared secret (§7.3) | validate + persist as "latest" |
| `/` (`/dashboard`) | GET | user session (§7.4) | render the private page |
| `/api/snapshot` | GET | user session | serve the stored snapshot (`Cache-Control: no-store`) |

**Store location (HIGH-fix): OUTSIDE every served static root** — e.g. `/var/lib/mt5dash/latest.json`, served **only** through the authenticated `GET /api/snapshot` handler. Add a proxy **`deny /data`** (defense-in-depth) and an **acceptance test: an unauthenticated `curl` of `/data/latest.json` (and any docroot path) must return 401/404.** Atomic write = temp file + `rename`, so the page never reads a half-written file. Graduate to `better-sqlite3` only if a historical equity curve is wanted.

**`/ingest` validation order (hardening, MED-fix):**
1. **Proxy caps body size first** (`client_max_body_size` / max request size, e.g. 64 KB) and rejects on `Content-Length` **before** the app reads or HMACs — an unauthenticated multi-hundred-MB POST is never buffered/hashed (no DoS on the box that also serves the user's other production apps).
2. App enforces `Content-Type: application/json` (`415` otherwise), then reads the **raw** body (still ≤ cap).
3. Verify HMAC/token (`timingSafeEqual`, else `401`); replay window (`401`).
4. **Strict typed schema validation:** `schema === 1`, required keys, **symbol allowlist** (`XAUUSD.stp`…), numeric coercion/bounds on all money fields (`400` on violation).
5. Store raw validated body + `received_at = now` → `200 {"ok":true}`. Track **`last_accepted_at`** distinct from `last_attempt_at`.

**Untrusted rendering:** the pushed body is untrusted (a token holder is a boundary). Every string field is **HTML-escaped** before render (the borrowed `bot/dashboard.py` f-string style must not emit raw fields), under the strict CSP above — no stored XSS into the owner's authenticated session.

**Page** (dark theme, may borrow `bot/dashboard.py` styling): header strip (login/server/currency, balance, equity, free margin, margin-level %, floating P&L colored, realized P&L 30d colored, freshness badge, "AutoTrading off (soft check)" read-only badge); open-positions table; closed-trades table newest-first with realized total + deal count; optional equity sparkline. Polls `GET /api/snapshot` every 15–30 s. **Staleness is computed from the receiver's `received_at`** (its own clock), **not** the ForexVPS `timestamp` (which is display-only) — so ForexVPS clock skew cannot falsify freshness. Thresholds (base = `push_interval_s`, default 45 s): `age ≤ 2×interval` → **LIVE** (green); `2×interval < age ≤ 10 min` → **DELAYED** (amber); `age > 10 min` → **STALE** (red, pinned banner, P&L/equity dimmed). The page also surfaces "last accepted push" so a rejected-but-attempting pusher is distinguishable from a dead one. The dashboard footer carries the no-edge/ownership disclosure (§8).

### 7.6 Subdomain + TLS

`mt5.argontechs.dev` on its own vhost (own auth scope, off the marketing apex). Caddy zero-config LE / nginx `certbot --nginx`. Force HTTPS + HSTS. Reverse proxy terminates TLS and forwards to the local app on loopback.

### 7.7 Observability & liveness (silence must not hide failure)

Because the bot's steady state is irregular silence, every outage must be made loud:

- **Rotating-file logging** (`logging.handlers.RotatingFileHandler`) for predict/push/reconnect/telegram failures — not `print()` a headless supervisor discards.
- **Bounded reconnect with escalating Telegram alerts** and a distinct **"launched-but-not-logged-in"** state (`account_info()` None though the terminal is up) — §4.8.
- **Telegram validated at startup** (`getMe` + one test send); a non-empty-but-wrong token/chat error is caught and surfaced (console + log), never silently printed.
- **Startup ping** (with recovered state summary) and a **daily health heartbeat/summary** (`HEALTH_INTERVAL_S`) carrying uptime, budget usage, last accepted push, and the current scoreboard — so a dead or misdelivering bot is noticed within a day, not "the market must be quiet."
- **Prerequisites documented:** terminal B saved-login enabled; **MT5 auto-update disabled** on both terminals (auto-update restarts break the pinned/portable assumption and the interactive session).

### 7.8 Deploy runbook (argontechs.dev, ordered & proxy-specific)

1. **DNS:** create `mt5.argontechs.dev` A record → box IP; **verify it resolves** before ACME.
2. **Firewall:** ensure `80/443` reach the box.
3. **Choose a free loopback port** (avoid collisions with existing pm2 apps): `ss -ltnp | grep 127.0.0.1` → pick e.g. `127.0.0.1:4319`.
4. **Vhost + auth exemption** (nginx example — `/ingest` exempt from page auth, still token-authed and rate-limited; body cap before app):
   ```nginx
   server {
     server_name mt5.argontechs.dev;
     client_max_body_size 64k;
     add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
     location / {            auth_basic "mt5"; auth_basic_user_file /etc/nginx/mt5.htpasswd;
                             proxy_pass http://127.0.0.1:4319; }
     location = /ingest {    auth_basic off;
                             limit_req zone=ingest burst=5 nodelay;
                             proxy_pass http://127.0.0.1:4319; }
     location /data { deny all; return 404; }     # store is outside docroot anyway
   }
   ```
   (Caddy equivalent: `basic_auth` on the site, a `handle /ingest` block without it, `rate_limit`, and `respond /data* 404`.)
5. **Issue/verify cert:** Caddy auto, or `certbot --nginx -d mt5.argontechs.dev`.
6. **Deploy** the app bound to the chosen loopback port; set env (`MT5_PUSH_TOKEN`, `DASH_*`).
7. **Hash one-liners:** Basic-Auth `htpasswd -nB user`; Caddy `caddy hash-password`; session `python -c "import argon2"` or bcrypt.
8. **Token rotation (two-box checklist):** set new `MT5_PUSH_TOKEN` on the receiver alongside the old (accept both briefly) → update ForexVPS env → restart pusher → confirm accepted pushes → drop the old token.
9. **Acceptance curls:** `curl -sf https://mt5.argontechs.dev/api/snapshot` → **401** without creds; `curl` of `/data/latest.json` and any docroot path → **401/404**; an unsigned/oversized `/ingest` POST → **401/413**; a correctly signed body → **200**.

---

## 8. Honest-value framing & hit-rate tracking

This is a **transparent decision-support tool, not an oracle**, and it says so **on every surface the user actually reads**, not just in this document. Evidence base: the LLM predictor tested at ~coin-flip (**52.8% direction**); no method tested on gold showed a proven edge; the "Quantum Signal" group's calls backtested at **-138% of account net of spread**.

- **No-edge line on every runtime footer** (new-signal, outcome, dashboard): *"This engine tested ~52.8% direction (coin-flip); no edge is proven — following such calls net of spread has historically lost money."*
- **Running scoreboard attached to the NEW-signal message** with the same prominence as entry/SL/TP (§5.6), so a user reading 200 authoritative-looking signals over months sees the coin-flip reality **at the decision moment**, not only in a delayed outcome message up to 24 h later.
- **All-in expectancy is the headline number** (mean-R over WIN+LOSS+EXPIRED); `WIN/(WIN+LOSS)` is a labelled secondary line; EXPIRED mean-R is separate; **`n/a` below the minimum sample** — a net-losing book cannot render as profitable (§5.6).
- **Confidence is relabelled** "model conviction (self-rated, uncalibrated — not a win probability)" and shown beside its **bucketed hit-rate** so higher self-rating is visibly not a higher hit-rate (§5.6).
- **R is net of an estimated round-trip cost** and disclosed as an estimate that a real fill may still beat or miss (§5.5).
- **Read-only approximation stated, not hidden:** outcomes inferred from polled bar High/Low; a fast wick between polls may be mis-ordered and is resolved **pessimistically as a loss**.
- **Dashboard footer:** *"Live-account mirror, read-only via investor login (AutoTrading off — soft check). Snapshots are pushed periodically and may lag the broker; outcome figures are broker-reported. For personal insight only. This is the user's own manual trading — not the signal bot's performance."*

**Direction-accuracy claim corrected (MED-fix).** The prior "directly recoverable from the predictions table" was unsupported (predictions were logged only on material-change HUNTING ticks — a biased subset — and nothing scored them). Now: (a) predictions are **also logged on a fixed cadence** (§6.1) for an unbiased sample, and (b) a small offline script **`bot/score_predictions.py`** scores each logged prediction's direction against the subsequently realized H1 move and prints the empirical direction accuracy (expected ~coin-flip). Until run, the framing states plainly that the 52.8% figure is from prior testing and that live direction accuracy **requires this offline analysis** — it is not asserted as automatically surfaced.

The tool's honesty *is* its value proposition: it reports its own coin-flip reality plainly enough that the user is persuaded by data, not assertion.

---

## 9. Windows deployment & supervision (must survive reboot and crash)

The MetaTrader5 package attaches to a **GUI terminal that only exists in an interactive desktop**, and `predictor.claude_cmd()` resolves `~/.local/bin` plus claude's OAuth in `%USERPROFILE%\.claude`. Under a Session-0 service (LocalSystem) `~` is a profileless service account with no auth and no visible terminal, so `account_info()` is None and `predict()` returns None every cycle while the process *looks* alive.

- **Forbid running as a Session-0 / LocalSystem service.**
- **Run under Task Scheduler "At log on"** of a **dedicated auto-logon Windows user**, in the **same interactive session** as the MT5 terminals and the existing demo bot (reuse whatever already keeps the demo bot alive). Configure **restart-on-failure** and **start-on-boot** (auto-logon → task triggers at logon).
- **Pin the task's "Start in"** directory; the process runs a **stdlib `.env` loader at startup** (one config mechanism end-to-end — no dependence on `set`/per-process env), and **logs which config vars are SET** (not their values) plus the **resolved absolute `SIGNAL_DB` path**. `SIGNAL_DB` **defaults to an absolute path** (`C:\MT5-Signal\signals.db`), so a System32 CWD cannot make §5.3 read an empty DB and re-fire duplicates.
- **The claude CLI must be authenticated once under that exact user profile** (the demo bot already relies on this — reuse it).
- **Disable MT5 auto-update** on both terminals (§7.7).
- **Acceptance criteria (explicit):** after a **reboot** the bot resumes automatically (auto-logon → task → rehydrate ACTIVE/COOLDOWN from `signals.db`); after a **crash** the task restarts it and it rehydrates without re-firing or losing an open signal; a startup Telegram ping confirms recovery.

---

## Appendix — Config / environment variables

| Constant | Env var | Default | Used by | Meaning |
|---|---|---|---|---|
| `POLL_SEC` | `SIGNAL_POLL_SEC` | 60 s | signal | Outer tick / outcome resolution cadence. |
| `EVAL_SEC` | `SIGNAL_EVAL_SEC` | 300 s (Max) | signal | Min LLM spacing while HUNTING. |
| `PLAN` | `SIGNAL_PLAN` | `max` | signal | `pro` auto-raises `EVAL_SEC` to 900 s. |
| `CONF_MIN` | `SIGNAL_CONF_MIN` | 60 | signal | Fire threshold (`>=`). |
| `MATERIAL_ATR_FRAC` | `SIGNAL_MATERIAL_ATR` | 0.15 | signal | Skip LLM if price moved < this × ATR and same bar. |
| `FRESH_ATR_FRAC` | `SIGNAL_FRESH_ATR` | 0.5 | signal | Entry must move > this × ATR to count as new. |
| `MIN_SL_ATR_FRAC` | `SIGNAL_MIN_SL_ATR` | 0.5 | signal | Min SL distance = max(this×ATR, spread). |
| `COMMISSION_USD_PER_LOT_RT` | `SIGNAL_COMMISSION_RT` | broker value | signal | Round-trip commission for net-R. |
| `COOLDOWN_SEC` | `SIGNAL_COOLDOWN` | 1800 s | signal | Refractory floor (cleared early by a new H1 bar). |
| `MAX_SIGNAL_AGE`/`horizon_sec` | `SIGNAL_MAX_AGE` | 86400 s | signal | Expire an unresolved ACTIVE signal. |
| `STALE_POLLS` | `SIGNAL_STALE_POLLS` | 3 | signal | Consecutive non-advancing tick reads ⇒ closed. |
| `MARKET_IDLE_SEC` | `SIGNAL_IDLE` | 900 s | signal | Sleep while market closed (never used while ACTIVE). |
| `PREDICT_TIMEOUT` | `SIGNAL_PREDICT_TIMEOUT` | 90 s | signal | Bounded predict timeout (ceiling 180). |
| `LLM_FAIL_ALERT_N` | `SIGNAL_LLM_FAIL_N` | 5 | signal | Consecutive predictor failures → Telegram alert. |
| `MIN_RESOLVED_FOR_RATES` | `SIGNAL_MIN_RESOLVED` | 10 | signal | Below this, rates show `n/a`. |
| `PREDICTION_LOG_CADENCE` | `SIGNAL_PRED_LOG_CADENCE` | 1/H1 bar | signal | Fixed-cadence prediction log (unbiased sample). |
| `FLIP_INVALIDATES` | `SIGNAL_FLIP_INVALIDATES` | off | signal | Optional early-invalidation on opposite higher-conf call. |
| `HEALTH_INTERVAL_S` | `SIGNAL_HEALTH` | 86400 s | signal | Daily health heartbeat. |
| `ALLOW_LIVE_TRADE` | `SIGNAL_ALLOW_LIVE` | off | signal | Opt-out of the fail-closed `trade_allowed` guard. |
| `TERMINAL_PATH` | `SIGNAL_MT5_PATH` | `C:\MT5-Live\terminal64.exe` | signal | Terminal-B exe (PORTABLE, attach by path). |
| `SIGNAL_EXPECTED_LOGIN` | `SIGNAL_EXPECTED_LOGIN` | — (required) | signal | LIVE investor login #; asserted on connect. |
| `DEMO_MT5_PATH` | `DEMO_MT5_PATH` | — | demo | Pin the demo terminal (run.py/preflight.py). |
| `DEMO_EXPECTED_LOGIN` | `DEMO_EXPECTED_LOGIN` | — | demo | Asserted demo login #. |
| `SYMBOLS` | `SIGNAL_SYMBOLS` | `XAUUSD.stp` | signal | Exact live symbol; USD-gold fallback; assert==expected. |
| `SIGNAL_DB` | `SIGNAL_DB` | `C:\MT5-Signal\signals.db` | signal | Absolute; separate from `bot_journal.db`; WAL + busy_timeout. |
| `SHARED_BUDGET_PATH` | `CLAUDE_BUDGET_PATH` | `C:\MT5-Shared\claude_budget.json` | both bots | Shared token-bucket state (locked). |
| `DEMO_RESERVE_PER_DAY` | `CLAUDE_DEMO_RESERVE` | 30 | budget | Demo-bot priority reserve. |
| `DEV_HEADROOM_FRAC` | `CLAUDE_DEV_HEADROOM` | 0.15 | budget | Reserved for interactive dev. |
| `SIGNAL_LLM_CAP_PER_DAY` | `CLAUDE_SIGNAL_CAP` | 150 | budget | Signal-bot daily draw cap. |
| `TG_TOKEN` | `TELEGRAM_TOKEN` | "" | signal | @BotFather token (console fallback + startup validation). |
| `TG_CHAT` | `TELEGRAM_CHAT_ID` | "" | signal | Target chat id. |
| `PUSH_INTERVAL_S` | `MT5_PUSH_INTERVAL` | 45 s | pusher | Snapshot cadence (display only). |
| `PUSH_URL` | `MT5_PUSH_URL` | `https://mt5.argontechs.dev/ingest` | pusher | HTTPS endpoint (cert verified, trust chain shipped). |
| `PUSH_TOKEN` | `MT5_PUSH_TOKEN` | — (required) | pusher + receiver | Shared secret for HMAC / bearer. |
| dashboard auth | `DASH_USER` / `DASH_PASS_HASH` / `SESSION_KEY` | — | receiver | Basic-auth or session credentials (hashed, env-only). |
| store path | `MT5DASH_STORE` | `/var/lib/mt5dash/latest.json` | receiver | Snapshot store OUTSIDE every web root. |

Contract math (display-only, never sizes an order): `XAUUSD.stp` 1 lot = 100 oz ⇒ account-currency figure = `price_move_usd × lots × 100`.