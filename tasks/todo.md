# Implementation Plan — Gold Signal Bot + Live-Account Dashboard

Derived from the FINAL SPEC. Build order is fixed: **signal bot first, dashboard second**. Each phase ends with a verification gate. Do not advance past a gate until its check passes.

Repo facts confirmed on disk: `bot/signalbot.py` exists (119-line rough draft to REVISE); `bot/{predictor,journal,executor,run,preflight,dashboard}.py` exist; `.gitignore` currently has only `.venv/ __pycache__/ *.pyc data/ .pytest_cache/`; **`bot_journal.db` is tracked in git** (must be removed); no `.env` files tracked yet.

Legend: **[USER]** = a manual action only the user can do. **[GATE]** = verification checkpoint.

---

## Phase 0 — Repo hygiene & structural separation (do this first, blocks everything)

- [ ] Rewrite `.gitignore` to add: `.env`, `.env.*`, `*.env`, `*.db`, `*.db-journal`, `*.db-wal`, `*.db-shm`, `*.sqlite*` (keep existing entries).
- [ ] `git rm --cached bot_journal.db` (and any other tracked DB); commit the removal with message "chore: stop tracking local DBs, add secret ignores".
- [ ] Create `bot/pricing.py` and **move** the pure `sl_tp_prices(direction, entry, sl_usd, tp_usd)` out of `bot/executor.py` into it (order-free module).
- [ ] In `bot/executor.py`, delete the moved body and `from bot.pricing import sl_tp_prices` (re-export) so the demo bot keeps working unchanged. Leave `place_order`/`sync_closed` where they are.
- [ ] Add a pre-commit / CI secret-scan check (a small `tools/check_secrets.sh` run in CI) that FAILS if any tracked file matches `*.env|*.db|*.sqlite*` OR if `MT5_PUSH_TOKEN|TELEGRAM_TOKEN|DASH_PASS|SESSION_KEY` appears in the staged diff.
- [ ] Add the **merge-gate** grep script `tools/no_order_code.sh`:
  ```
  grep -REn '\.order_send\(|order_check\(|place_order\(|sync_closed\(' \
       bot/signalbot.py bot/pusher.py bot/snapshot.py bot/pricing.py dashboard/ ; test $? -eq 1
  ```
  Plus an import assertion: `bot/signalbot.py` must not import `bot.executor`; the receiver must not import MetaTrader5. Wire both into CI as a **pre-merge gate**.
- [ ] **[GATE]** `bash tools/no_order_code.sh` returns nothing (exit success); `git ls-files | grep -E '\.db$'` is empty; existing demo-bot tests still pass (`sl_tp_prices` import path intact); `python -c "import bot.pricing"` works.

---

## Phase 1 — Shared Claude budget (`bot/llm_budget.py`) — BLOCKER gate before any LLM wiring

- [ ] Create `bot/llm_budget.py`: a JSON state file at `SHARED_BUDGET_PATH` (default `C:\MT5-Shared\claude_budget.json`) with a co-located lock file; `with budget_lock():` context using **`msvcrt.locking`** on Windows (stdlib), POSIX `fcntl.flock` fallback for local dev/tests.
- [ ] Track usage against BOTH the plan's rolling **5-hour window** and the **weekly cap**. Implement two reserves: **demo priority reserve** (`DEMO_RESERVE_PER_DAY`, default 30) drawable only by `caller=="demo"`; **dev headroom** (`DEV_HEADROOM_FRAC`, default 0.15) never drawn by either bot.
- [ ] Public API `acquire(caller: str, priority: str) -> bool` — global (cross-symbol), records a spend on success, returns False when a cap/reserve boundary would be crossed. Signal cap = `SIGNAL_LLM_CAP_PER_DAY` (default 150).
- [ ] Log resolved caps + current window usage at import/startup.
- [ ] Wire `bot/run.py` (demo bot) to call `budget.acquire("demo", priority="high")` before its hourly `claude -p`; on denial it skips that hourly look (should be rare given the reserve).
- [ ] Unit tests: reserve isolation (signal cannot draw the demo reserve), headroom never consumed, weekly cap enforced, concurrent acquire is mutually exclusive under the lock.
- [ ] **[GATE]** Tests green; a scripted 200-call signal loop cannot reduce demo availability below 30/day; dev headroom remains.

**Subscription-cost guardrail (design-level):** the real bound on spend is this bucket, NOT `EVAL_SEC`. Recommend **Max**; on **Pro** set `SIGNAL_PLAN=pro` (auto-raises `SIGNAL_EVAL_SEC` to 900 s). Startup MUST log the resolved plan + caps.

---

## Phase 2 — Predictor honesty & pricing helpers

- [ ] Augment `bot/predictor.py`: on non-zero `claude` exit or a recognizable rate-limit/refusal in stderr, raise `PredictorUnavailable` (or return sentinel `{"error": ...}`). A successful run with no setup still returns normal `None`/`FLAT`. Do NOT interpolate any token/secret into logs.
- [ ] Confirm `build_snapshot(df) -> (text, current_price)` and `predict(snapshot, timeout=180) -> {...}|None` signatures are unchanged for the demo bot.
- [ ] **[GATE]** `python -c "from bot.predictor import PredictorUnavailable"`; a simulated CLI failure raises `PredictorUnavailable`, a normal empty result returns `None`.

---

## Phase 3 — Journal / data model additions (`bot/journal.py`)

- [ ] In `journal.connect()`, set `PRAGMA journal_mode=WAL` and `PRAGMA busy_timeout=5000`. Confirm `SIGNAL_DB` default resolves to an **absolute** path `C:\MT5-Signal\signals.db` (never `bot_journal.db`) and the resolved path is logged.
- [ ] Add `ensure_signals_table(con)` creating the `signals` table exactly per spec §6.2, including:
  ```sql
  CREATE UNIQUE INDEX IF NOT EXISTS ux_signals_one_active
      ON signals(symbol) WHERE status = 'active';
  ```
  Columns include `last_session_price`, `last_session_ts`, `setup_key`, `horizon_sec`, `r_mult` (net), `reason`, etc.
- [ ] Add helpers: `log_signal(con, p, sym, entry, sl, tp) -> id` (INSERT status='active' + COMMIT), `load_signal(con, id)`, `load_active(con, sym)`, `resolve_signal(con, id, outcome, exit_px, r_mult, reason)` (UPDATE resolved + COMMIT), and `signal_stats(con, min_resolved=10)` per §5.6 (all-in expectancy PRIMARY, win-rate-of-resolved SECONDARY, expired-R separate, `by_conf` buckets, `enough` flag, empty-safe, `n/a` below min sample).
- [ ] Leave the `trades` table created-but-unused by the signal bot (no `open_trade`/`close_trade` calls).
- [ ] Unit-test `signal_stats` on an empty DB (no crash, all `None`/`n/a`) and on a mixed W/L/E fixture (expectancy counts EXPIRED).
- [ ] **[GATE]** `ensure_signals_table` idempotent; inserting two `status='active'` rows for the same symbol raises `IntegrityError`; `signal_stats` returns `n/a` under 10 resolved.

---

## Phase 4 — Pure resolution + net-R + freshness (unit-testable core)

- [ ] Add pure `resolution(sig, high, low, last, now, market_closed)` per §5.5 (returns `None | ('LOSS',sl,'sl') | ('WIN',tp,'tp') | ('EXPIRED',price,reason)`; **pessimistic tie-break = LOSS**; SL checked first; weekend path returns `('EXPIRED', last_session_price, 'market_closed')`).
- [ ] Add `net_r(sig, exit_px, mt5, sym)`: `r = (gross_move - (spread_usd + COMMISSION_USD_PER_LOT_RT)) / sig.sl_usd`. Add `current_spread_usd(mt5, sym)`.
- [ ] Add `is_fresh(last_fired, p, entry, atr)` keyed on **ATR** (`FRESH_ATR_FRAC` default 0.5), NOT on per-call `sl_usd`.
- [ ] Add `market_open(mt5, sym, hist, stale_polls=3)` — liveness by **tick.time advancing**, debounced over `STALE_POLLS` consecutive non-advancing reads + one short re-confirm; offset-agnostic. Compute + store server-time offset at startup (`median(tick.time - time.time())`).
- [ ] Unit tests for `resolution`: both-barriers-in-one-bar → LOSS; wick in `iloc[-2]` caught via scanned high/low; horizon expiry; weekend expiry at last in-session price. Tests for `market_open` debounce (single transient stale does NOT flip closed).
- [ ] **[GATE]** All pure-function tests green with no MT5 import required (pass fixtures).

---

## Phase 5 — Revise `bot/signalbot.py` (the rough draft → continuous monitor)

Rewrite the existing 119-line draft. **Remove** the `if bar == last[s]: continue` once-per-bar gate. Keep/replace its `format_signal()` + `send_telegram()` with the richer messages below.

- [ ] **Config loader:** stdlib `.env` loader at process start (`load_dotenv_stdlib()`); `log_config_present()` logs WHICH vars are SET (not values) + the resolved absolute `SIGNAL_DB` path.
- [ ] **Connect/identity (§4.8, fail-closed):** `ensure_connected(mt5, SIGNAL_MT5_PATH, SIGNAL_EXPECTED_LOGIN)` — pinned path, portable terminal; hard-exit (`fatal()`=`SystemExit`) if `account_info() is None` on initial connect, if `login != SIGNAL_EXPECTED_LOGIN`, or if `trade_allowed is True` (unless `ALLOW_LIVE_TRADE`). Distinct **launched-but-not-logged-in** alert. Bounded reconnect with escalating Telegram alerts + capped 300 s backoff. Do NOT push snapshots until login + read-only soft check confirmed.
- [ ] **Symbol resolution:** default `SIGNAL_SYMBOLS=XAUUSD.stp`; tighten `resolve_symbol` fallback to USD-quoted gold only; **assert `resolved == expected`** before the loop (hard-exit otherwise).
- [ ] **State machine (§4.3):** per-symbol `S` dict (HUNTING/ACTIVE/COOLDOWN) with `last_eval_ts/px/bar`, `last_proc_bar`, `active`, `last_fired`, `cooldown_until`, `llm_cooldown`, `tick_hist`.
- [ ] **`forming_snapshot(mt5, sym)` (§4.2):** returns `(df, snap, price, atr)`, retaining `df` for multi-bar scan.
- [ ] **`guarded_predict(snap)` (§4.1a):** wraps `predict()`; genuine `None`/`FLAT` → quiet; `PredictorUnavailable` → increment failure counter, rotating-file log, exponential `llm_cooldown = min(llm_cooldown*2, 1800)` starting at `EVAL_SEC`; after `LLM_FAIL_ALERT_N` (5) → Telegram alert. Reset on success.
- [ ] **`tick_flat` (HUNTING, §4.4):** market-open guard → cooldown/throttle guards → material-change pre-filter (`MATERIAL_ATR_FRAC` 0.15, same bar) → `budget.acquire("signal","normal")` (denial = spent slot, no claw-back) → `guarded_predict` → `journal.log_prediction` (every look) → fire predicate (§5.4: `conf>=60`, `sl_usd >= max(MIN_SL_ATR_FRAC*atr, spread_usd)`, `tp_usd>0`, `is_fresh`) → on fire: `sl_tp_prices` (from `bot.pricing`), `log_signal` (INSERT+COMMIT **before** notify), catch `IntegrityError` → adopt existing active row, `send_signal_message`, set state ACTIVE.
- [ ] **`tick_active` (ACTIVE, §4.5):** market-open guard (hold, never infer on stale price) → scan every bar since `last_proc_bar` + live extremes (max-High/min-Low) → `resolution()` → on verdict: `net_r`, `resolve_signal` (UPDATE+COMMIT), COOLDOWN, `send_outcome_message`. NO LLM here. Update `last_session_price/ts` each in-session poll.
- [ ] **`FLIP_INVALIDATES`** optional (default off).
- [ ] **Rehydrate (§5.3):** `rehydrate(con, sym)` reconstructs ACTIVE (all active rows, no symbol filter) and COOLDOWN + seeds `last_fired` from most-recent resolved row; never re-notify; a signal expired while offline resolves EXPIRED on first poll.
- [ ] **Main loop (§4.9) ordering (MED-fix):** per cycle — (1) ACTIVE resolution + COOLDOWN clearing first; (2) snapshot push every `PUSH_INTERVAL_S` (only if `read_only_confirmed`, wrapped so it never raises into the loop); (3) HUNTING LLM last, off the critical path, bounded `SIGNAL_PREDICT_TIMEOUT` (90 s, ceiling 180); (4) daily health heartbeat. `time.sleep(MARKET_IDLE_SEC if idle else POLL_SEC)`; **while ACTIVE never use `MARKET_IDLE_SEC`.** One tick error never kills the bot.
- [ ] **Telegram (§7.7):** `validate_telegram_or_fallback()` at startup (`getMe` + one test send); catch wrong-token/chat 400 and surface to console+log (never silently print); token never in any logged URL/exception; fallback to console if unconfigured. `telegram_startup_ping(state)` with recovered-state summary; `telegram_alert()` for reconnect/predictor failures.
- [ ] **Messages (§5.6/§8):** `send_signal_message` (direction, entry, SL+$risk, TP+$reward, R:R, **"Model conviction N% (self-rated, uncalibrated — NOT a win probability)"**, why, **scoreboard with same prominence as entry/SL/TP**, no-edge footer, conviction-bucketed hit-rate). `send_outcome_message` (outcome header, entry→exit, net R, hold time, scoreboard, read-only approximation disclosure, no-edge line).
- [ ] **Logging:** `logging.handlers.RotatingFileHandler` for predict/push/reconnect/telegram failures.
- [ ] **[GATE]** Local dry run (mock MT5 + `claude` stub): loop stays HUNTING on flat, fires exactly once on a confident fresh setup, goes ACTIVE/quiet, resolves on a scripted SL/TP touch, enters COOLDOWN; restart mid-ACTIVE rehydrates without re-firing; `no_order_code.sh` still clean.

---

## Phase 6 — Offline scorer (`bot/score_predictions.py`)

- [ ] Add `bot/score_predictions.py`: scores each logged prediction's direction against the subsequently realized H1 move; prints empirical direction accuracy (expected ~coin-flip).
- [ ] In `signalbot.py`, log a prediction on a **fixed cadence** (`PREDICTION_LOG_CADENCE`, ~1/H1 bar while HUNTING) for an unbiased sample, in addition to material-change looks.
- [ ] **[GATE]** Run scorer on the dry-run DB; it prints an accuracy figure without error.

---

## Phase 7 — Snapshot builder + pusher (`bot/snapshot.py`, `bot/pusher.py`)

- [ ] Create `bot/snapshot.py`: `build_account_snapshot(mt5)` from `account_info()` + `positions_get()` + `history_deals_get()`, producing the §6.3 JSON (schema 1). Convert ALL broker timestamps to **UTC** using the server offset. Set `read_only_soft` from `trade_allowed==False` (labelled soft). No order code.
- [ ] Create `bot/pusher.py` (stdlib `urllib` + `hmac`): `push(snapshot)` serializes the body **once**, computes `X-Signature: sha256=<hex>` = HMAC-SHA256(`MT5_PUSH_TOKEN`, raw bytes), sets `X-Timestamp`, sends the identical bytes to `MT5_PUSH_URL`. Verify TLS cert (ship `certifi`/`truststore` trust chain); ~10 s timeout wrapped in try/except; inspect HTTP status, log/alert on non-200; fire-and-forget (never stalls signal generation). Minimum fallback: `Authorization: Bearer <token>` constant-time.
- [ ] **[GATE]** `no_order_code.sh` includes `bot/snapshot.py` + `bot/pusher.py` and returns nothing; a unit test signs a body and a local receiver stub verifies the HMAC over the raw bytes.

---

## Phase 8 — Demo-bot pinning (safety so terminal B can't be latched by mistake)

- [ ] Update `bot/run.py` and `bot/preflight.py` to pin the demo terminal by `DEMO_MT5_PATH` and assert `DEMO_EXPECTED_LOGIN` at startup/reconnect (hard-exit on mismatch), mirroring the signal bot.
- [ ] **[GATE]** Demo bot refuses to start if attached to any login other than `DEMO_EXPECTED_LOGIN`.

---

## Phase 9 — ForexVPS deployment (Windows Server, 38.48.127.70, RDP 42014)

### 9a. Second MT5 terminal (Terminal B, LIVE investor, PORTABLE)
- [ ] Install a **second, separate** MT5 into `C:\MT5-Live\` as a **portable** install (own data dir; run `terminal64.exe /portable`), distinct from the demo Terminal A.
- [ ] **[USER]** Log Terminal B into the **LIVE STMarket** account with the **INVESTOR (read-only) password** via the MT5 UI; enable **saved login** so it reconnects on restart. Confirm the title/account shows the live login and AutoTrading is off.
- [ ] **[USER]** Disable **MT5 auto-update** on BOTH Terminal A and Terminal B (auto-update restarts break the pinned/portable + interactive-session assumptions).
- [ ] Add the XAUUSD.stp symbol to Market Watch in Terminal B.
- [ ] **[GATE]** From a Python process: `mt5.initialize(path=r"C:\MT5-Live\terminal64.exe")` → `account_info().login == SIGNAL_EXPECTED_LOGIN`, `trade_allowed == False`, `symbol_info_tick("XAUUSD.stp")` returns a live advancing tick. Terminal A (demo) still runs independently.

### 9b. Secrets, dirs, config on the VPS
- [ ] Create dirs: `C:\MT5-Signal\` (DB), `C:\MT5-Shared\` (budget), a logs dir.
- [ ] **[USER]** Create the ForexVPS `.env` (restrictive perms, never committed) with: `SIGNAL_MT5_PATH`, `SIGNAL_EXPECTED_LOGIN`, `DEMO_MT5_PATH`, `DEMO_EXPECTED_LOGIN`, `SIGNAL_DB=C:\MT5-Signal\signals.db`, `CLAUDE_BUDGET_PATH`, `SIGNAL_PLAN`, `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`, `MT5_PUSH_URL=https://mt5.argontechs.dev/ingest`, `MT5_PUSH_TOKEN` (long random, shared with dashboard).
- [ ] **[USER]** Get the **Telegram bot token** from @BotFather and the **chat id** (message the bot, read `getUpdates`), put both in `.env`.
- [ ] **[USER]** Confirm the `claude` CLI is authenticated under the **dedicated auto-logon user's** profile (the demo bot already relies on this — reuse it).
- [ ] **[GATE]** Startup log shows all required vars SET, resolved `SIGNAL_DB` absolute path, resolved plan + budget caps, and a successful Telegram `getMe` + test message arrives on the phone.

### 9c. Supervision (Task Scheduler, interactive session — NO Session-0 service)
- [ ] Create a Task Scheduler task **"At log on"** of the dedicated **auto-logon** user, in the **same interactive session** as the MT5 terminals + demo bot. Configure **restart-on-failure** and **start-on-boot**. Pin the task's **"Start in"** directory.
- [ ] Do NOT run as a LocalSystem / Session-0 service.
- [ ] **[GATE] (acceptance criteria §9):** after a **reboot**, auto-logon → task → bot rehydrates ACTIVE/COOLDOWN from `signals.db` and sends a startup ping; after a **kill** (simulated crash), the task restarts it and it rehydrates **without re-firing or losing** an open signal.

---

## Phase 10 — argontechs.dev dashboard (second VPS, Linux, existing web box)

### 10a. Stack + receiver app
- [ ] **Stack choice:** a small stdlib-friendly Node service (or a Nuxt/Nitro server route if reusing the existing Node stack). It holds **no MT5 code and no order code**. Bind the app to `127.0.0.1:<free loopback port>` (pick via `ss -ltnp | grep 127.0.0.1`, e.g. 4319, avoiding pm2 collisions).
- [ ] `POST /ingest` (token auth only): proxy caps body size FIRST → `Content-Type: application/json` (415) → read **raw** body → HMAC over raw bytes with `timingSafeEqual` (401) → replay window `|received_at - X-Timestamp| > 600s` soft-fail (401) → **strict typed schema** validation (`schema===1`, required keys, **symbol allowlist** `XAUUSD.stp`, numeric bounds on money) (400) → **atomic write** (temp + rename) to `/var/lib/mt5dash/latest.json` with `received_at` → `200 {"ok":true}`. Track `last_accepted_at` vs `last_attempt_at`. No secrets in logs/URLs.
- [ ] `GET /` (`/dashboard`, user auth): render the private dark page.
- [ ] `GET /api/snapshot` (user auth): serve `latest.json` with `Cache-Control: no-store` + staleness from **`received_at`**.
- [ ] **Store OUTSIDE every web root** at `/var/lib/mt5dash/latest.json` (`MT5DASH_STORE`); served only via `/api/snapshot`.
- [ ] **[GATE]** `no_order_code.sh` covers the receiver dir and returns nothing; CI asserts the receiver imports no MT5.

### 10b. Dashboard page
- [ ] Dark page (may borrow `bot/dashboard.py` styling but **HTML-escape every string field** — untrusted body): header strip (login/server/currency, balance, equity, free margin, margin-level %, floating P&L colored, realized 30d colored, freshness badge, "AutoTrading off (soft check)" read-only badge); open-positions table; closed-trades table newest-first + realized total + deal count; optional equity sparkline. Poll `/api/snapshot` every 15–30 s. Staleness thresholds off `push_interval_s` base (45 s): ≤2× → LIVE green; ≤10 min → DELAYED amber; >10 min → STALE red pinned banner + dimmed P&L. Surface "last accepted push". Footer = no-edge/ownership disclosure (§8).
- [ ] Set security headers: `X-Frame-Options: DENY` / CSP `frame-ancestors 'none'; default-src 'self'; script-src 'self'`, `Referrer-Policy: no-referrer`, HSTS.

### 10c. Auth + subdomain + TLS (deploy runbook §7.8, ordered)
- [ ] **[USER]** Create DNS **A record** `mt5.argontechs.dev` → box IP; verify it resolves before ACME.
- [ ] Ensure firewall lets `80/443` reach the box.
- [ ] Add the vhost (nginx or Caddy) per §7.8: `client_max_body_size 64k`; HSTS; `location /` behind **Basic Auth** (or app session); `location = /ingest` with **auth_basic off** but token-authed + `limit_req` rate-limit; `location /data { deny all; return 404; }`.
- [ ] Issue TLS (Caddy auto / `certbot --nginx -d mt5.argontechs.dev`); force `:80→:443` + HSTS.
- [ ] **[USER]** Generate the dashboard auth hash (`htpasswd -nB user` / `caddy hash-password` / argon2) and set `DASH_USER`/`DASH_PASS_HASH`/`SESSION_KEY` + `MT5_PUSH_TOKEN` in the box env (env-only, restrictive perms).
- [ ] Ensure NTP is running on BOTH boxes (replay window depends on it).
- [ ] **[GATE] acceptance curls:** `curl -sf https://mt5.argontechs.dev/api/snapshot` → **401** without creds; `curl` of `/data/latest.json` and any docroot path → **401/404**; unsigned or oversized `/ingest` POST → **401/413**; a correctly-signed body → **200** and the page shows fresh data.

---

## Phase 11 — End-to-end integration & token rotation drill

- [ ] Start the pusher on the ForexVPS (already inside the signal-bot loop, §4.9 step 2). Confirm the dashboard flips to **LIVE** within 2× interval and mirrors the real live balance/equity/positions.
- [ ] Kill the dashboard briefly; confirm the signal bot keeps generating signals (push is fire-and-forget) and the dashboard shows STALE, then recovers.
- [ ] **Token-rotation checklist:** set a new `MT5_PUSH_TOKEN` on the receiver (accept old+new briefly) → update ForexVPS env → restart pusher → confirm accepted pushes → drop the old token.
- [ ] **[GATE]** One full loop verified: live read → signal to phone → outcome tracked → snapshot pushed → private dashboard renders it; rotation completes with zero dropped pushes.

---

## Subscription-cost guardrails (summary)

- [ ] BOTH `claude -p` callers pass through `bot/llm_budget.py` (`acquire()` before every call). No LLM call bypasses the bucket.
- [ ] Demo-bot **priority reserve** (30/day) + **dev headroom** (15%) enforced; signal cap 150/day.
- [ ] Denials **skip the look** (advance `last_eval_ts`, no claw-back retry).
- [ ] `predict()` called ONLY while HUNTING, NEVER while ACTIVE (ACTIVE quiet is the primary cost bound).
- [ ] Predictor throttle/refusal → **exponential LLM cooldown** (distinct from "no signal").
- [ ] Plan set correctly: Max, or `SIGNAL_PLAN=pro` (auto-raises `EVAL_SEC` to 900 s). Startup logs resolved caps + window usage.

---

## Explicit safety gates (all must hold before "done")

- [ ] **Server-enforced read-only:** Terminal B logged in with the **investor** password; no `mt5.login(...)` anywhere; attach by path only.
- [ ] **Zero order code:** `no_order_code.sh` returns nothing across `signalbot.py`, `pusher.py`, `snapshot.py`, `pricing.py`, and the receiver; `signalbot.py` does not import `bot.executor`; receiver imports no MT5.
- [ ] **Fail-closed guard:** hard-exit if `account_info() is None`, `login != SIGNAL_EXPECTED_LOGIN`, or `trade_allowed is True` (unless `ALLOW_LIVE_TRADE`); snapshots refused until login + read-only soft check confirmed.
- [ ] **Terminal↔account binding:** both terminals pinned by path + expected-login asserted at startup and every reconnect; Terminal B is portable.
- [ ] **Private financial data:** no anonymous read path; store outside every web root; `/api/snapshot` and page behind auth; `/ingest` token-authed + rate-limited + body-capped; all HTTPS + HSTS.
- [ ] **Honesty on every surface:** all-in expectancy PRIMARY (counts EXPIRED); win-rate labelled secondary; conviction relabelled + bucketed; net-of-cost R; read-only approximation disclosed; no-edge line on new-signal + outcome + dashboard footer; scoreboard attached to the new-signal message.

---

## Definition of Done

- [ ] Signal bot runs continuously on the ForexVPS as a read-only monitor: fires only on **fresh, confident (≥60)** setups, goes quiet while ACTIVE, reports **poll-inferred, net-of-cost** outcomes, and self-scores honestly with the no-edge framing on every message.
- [ ] It shares the one Claude subscription politely via the file-locked budget bucket with a demo reserve and dev headroom; it never starves the demo bot.
- [ ] It **survives reboot and crash** (Task Scheduler in the interactive session; rehydrates ACTIVE/COOLDOWN from an absolute-path `signals.db`; startup ping confirms recovery) and never re-fires or loses an open signal.
- [ ] The **same live read** feeds an outbound HMAC-signed snapshot push (fire-and-forget, cert-verified) to `mt5.argontechs.dev`.
- [ ] The **private dashboard** on argontechs.dev renders the user's real live-account performance (balance/equity/floating & realized P&L/positions/closed trades) behind auth, store outside every web root, with correct `received_at`-based staleness and the ownership/no-edge footer.
- [ ] All safety gates above pass; CI enforces the no-order-code grep, the receiver-no-MT5 assertion, and the secret scan; `bot_journal.db` is untracked and secrets are git-ignored.
- [ ] It **never trades** — no order code, investor login, fail-closed guard, all verified.