# Live XAUUSD Trading Bot + Learning Knowledge Base — Design

**Date:** 2026-07-02
**Status:** awaiting user approval
**Decisions locked with user:** LLM predictor + learning KB · 0.03 lots fixed · $50/day loss cap · $200 equity kill-switch · 1 position max · demo bot retired (live replaces it) · live bot runs on the DEFAULT terminal (`C:\Program Files\MetaTrader 5\terminal64.exe`, ex-demo) re-logged to #30157 with the master password; the signal bot keeps `C:\MT5-Live` on the investor read-only password · Approach A (evolve in place)

## 1. Goal and honest framing

Auto-trade XAUUSD.stp on the STMarket-Live account #30157 (≈$394) from the ForexVPS, using the existing Claude-CLI predictor, wrapped in a knowledge base that provably changes behavior from its own trade history.

**No engine we have tested has a proven edge** (scalping PF 0.76, ML gate DSR 0.016/PBO 0.70, LLM ~coin-flip on demo). This bot therefore treats risk control as the primary system and the predictor as the hypothesis under live test. The user chose the risk envelope knowingly: at 0.03 lots, the $50 daily cap ≈ 3–5 consecutive losing trades/day on typical gold stops, and the $200 floor allows losing ~half the account before forced stop.

**What "learns as it trades" means here (and what it does not):** ~100 closed trades in 2–3 months is far too few to train a model (that is how the PBO-0.70 overfit happens). It IS enough for: (a) retrieval of similar past setups + outcomes into every prompt, (b) honest rolling self-stats shown to the LLM, (c) deterministic self-throttling gates, (d) periodic LLM-distilled "lessons" notes. Learning is **advisory to the LLM and deterministic in the gates** — no gate is ever LLM-controlled.

## 2. Architecture (Approach A — evolve in place)

New modules in the existing `bot/` package; everything else is reuse.

| Module | Role |
|---|---|
| `bot/risk.py` (new) | Pure, ordered, deterministic pre-trade gates + dynamic confidence threshold. Unit-tested offline. |
| `bot/kb.py` (new) | Knowledge base: decision-context capture, outcome grading (R-multiples), similar-setup retrieval, rolling aggregates, lessons storage, prompt-block assembly. |
| `bot/live_run.py` (new) | The live loop. Path-pinned + login-pinned + `LIVE_TRADING=YES` gated. Replaces `run.py` (demo) in operation. |
| `bot/notify.py` (new, tiny) | `send_telegram()` extracted from `signalbot.py`; both import it. Order-free. |
| `tools/preflight_live.py` (new) | No-LLM go/no-go check before first run (see §7). |
| `tools/enable_live.py` (new, tiny) | Views/sets/clears the kill flag in `bot_state` (manual re-enable is deliberate). |
| Reused | `executor.place_order`/`sync_closed`, `journal`, `predictor.guarded_predict` (+extended prompt), `llm_budget.Budget` (live bot takes over the demo caller's reserve), `pricing`, `mt5read`, `score_predictions`, `snapshot`/`pusher` dashboard push (unchanged). |

The signal bot's no-order-code gate stays green: `live_run`, `risk`, `kb` never enter the signal bot's import graph (`notify.py` does, and is order-free). `tools/check_readonly_imports.py` continues to enforce this in CI.

**Magic number:** live bot uses a NEW magic `770427` (demo was `770426`) so broker history and journal attribution never mix.

## 3. Database (extends `bot_journal.db`; idempotent migrations in `journal.py` style)

- `trades` + `account_login INTEGER` column; existing rows backfilled `109093085` (demo). Live rows write `30157`.
- `decision_context(id, pred_id, ts, rsi, adx, atr, ema_spread, hour_utc, dow, spread_pts, price, kb_block TEXT)` — numeric features for k-NN plus the exact KB text shown to the LLM (audit trail).
- `lessons(id, ts, version, text, n_closed_at)` — distilled lessons, versioned, latest injected.
- `bot_state(key TEXT PRIMARY KEY, value TEXT)` — `kill_flag`, `kill_reason`, `last_bar_ts` (crash-safe same-bar dedup), `llm_cooldown_until`.

Existing demo predictions/trades **seed the KB**: retrieval and aggregates use all graded history, each row labeled demo/live so the LLM sees which is which.

## 4. Risk gates (`bot/risk.py`) — evaluated in order, first failure skips the trade

1. `kill_flag` not set.
2. Equity ≥ **$200**, else set `kill_flag` + Telegram alert; only `tools/enable_live.py` clears it. (Kill switch stops NEW trades; an open position rides its broker-side SL/TP — the loop keeps running to sync/alert.)
3. Daily loss cap: realized PnL of trades closed today (UTC) + current floating PnL > **−$50**, else no new trades until next UTC day (Telegram once).
4. Open positions with our magic == 0 (max **1**).
5. Spread ≤ `SPREAD_MAX_PTS` (default 60; normal ≈ 38).
6. LLM call sanity: direction ∈ {BUY, SELL}, `conf ≥ dynamic threshold`, `2 ≤ sl_usd ≤ 20`, `2 ≤ tp_usd ≤ 40`.
7. `order_check` margin validation passes for 0.03 lots.

**Tier-1 cost-hygiene amendment (2026-07-02, user-approved):** SL floor raised $2→$4 (~10× spread; the fixed $0.38/oz toll is a 19% handicap on a $2 stop), spread ceiling tightened 60→48 pts (normal ≈38), new gate `rr<1.5` (TP ≥ 1.5× SL so wider targets amortize the spread), new gate `rollover` (no entries 21:00–22:59 UTC — NY close/daily rollover thin book). All deterministic; `check_gates` gains a required `hour_utc` argument.

**User-strategy risk rules (2026-07-02, from the user's strategy doc):** `loss_streak` gate — 3 consecutive losing closes pause new entries until the next 8h session block; `low_vol` gate — skip when ATR14 is not above its 20-bar mean ("avoid low volatility"). Both trade-removing only. Tier-2 bucket gate (`bucket:<Session:DIR>`) blocks any (direction, session) bucket at ≥20 scored samples with <35% hit rate — thresholds pre-registered before live data existed.

**Dynamic confidence threshold (deterministic learning):** base 60. Over the last 20 scored predictions (via `score_predictions` logic): hit-rate < 45% → 70; < 40% → 75; recovery to ≥ 50% → back to 60. Pure table-driven function, unit-tested.

Every gate rejection is journaled with its reason — skips are data too.

## 5. Learning knowledge base (`bot/kb.py`)

- **Capture:** at each prediction, store the numeric features + the KB block shown.
- **Grade:** on trade close, R-multiple = `pnl / (sl_usd × 100 × lots)`; on unfilled predictions, direction-accuracy via the existing scorer.
- **Retrieve:** top-5 similar past setups by z-normalized Euclidean distance over (rsi, adx, atr, ema_spread, hour-of-day sin/cos, spread) — plain Python over SQLite rows (hundreds of rows; no new deps). Rendered as e.g. `2026-07-03 BUY conf70 → −1.0R (SL hit) [live]`.
- **Aggregates:** last-20 hit-rate, by-direction, by-session-bucket (Asia/London/NY), live vs demo, lifetime R expectancy.
- **Lessons:** after every 10 newly closed trades, ONE extra Claude CLI call (within budget) summarizes the full journal into ≤10 bullet lessons; stored as a new version; latest version injected into every prompt. Advisory only — lessons never touch gates.
- **Prompt block:** appended to the existing snapshot prompt: `YOUR TRACK RECORD (real, from your own journal)` + aggregates + similar setups + latest lessons + "History is context; judge the current setup on its own merits."

## 6. Live loop (`bot/live_run.py`)

Startup (any failure = refuse to start, loud):
- `mt5.initialize(path=LIVE_MT5_PATH)` — env **mandatory** (no default-attach).
- `account_info().login == LIVE_EXPECTED_LOGIN` (mandatory env, `30157`).
- `trade_mode == ACCOUNT_TRADE_MODE_REAL` and env `LIVE_TRADING=YES` (both required — inverse of the demo guard).
- `terminal_info().trade_allowed` (AutoTrading enabled) — else exit with instructions.
- Resolve symbol; rehydrate any open position by magic; read `last_bar_ts` from `bot_state`.

Per new closed H1 bar: `budget.acquire("live")` → snapshot + KB block → `guarded_predict` → `log_prediction` + `kb.capture` → risk gates → `executor.place_order(sym, dir, 0.03, sl, tp, 770427)` → `open_trade(account_login=30157)` → persist `last_bar_ts` → Telegram.

Every 60s poll: `sync_closed` → on newly closed trade: grade R, Telegram (PnL, R, running stats), maybe distill lessons → kill-switch + daily-cap checks. `PredictorUnavailable` → exponential cooldown persisted in `bot_state` (same pattern as signal bot). 5 consecutive loop errors → Telegram alert. Weekend/closed market: loop idles naturally (no new bars).

Telegram notifies on: order opened, order rejected, trade closed, daily cap hit, kill switch, predictor cooldown, repeated loop errors, startup/shutdown.

## 7. Rollout

**User's physical checklist (the only manual steps):**
1. Stop the demo bot process/Task-Scheduler entry (its terminal is about to become the live one).
2. RDP to the VPS → **default terminal** `C:\Program Files\MetaTrader 5\terminal64.exe` → File → Login to Trade Account → account `30157`, **master password**, server STMarket-Live. (`C:\MT5-Live` stays untouched on the investor password for the signal bot.)
3. Enable **AutoTrading** (toolbar button) + Tools → Options → Expert Advisors → allow algorithmic trading.

**Deploy:** `git pull` on VPS → set env (`LIVE_MT5_PATH=C:\Program Files\MetaTrader 5\terminal64.exe`, `LIVE_EXPECTED_LOGIN=30157`, `LIVE_TRADING=YES`, existing `TELEGRAM_*`) → run `tools/preflight_live.py`, which checks with NO LLM call: terminal attach at pinned path, login/REAL/trade_allowed, symbol + filling mask, `order_check` margin for 0.03 lots, DB migration dry-run, budget file, Telegram ping. All green → start `live_run.py` supervised (user watching Telegram) for the first session → then Task Scheduler auto-start. Checklist appended to `docs/deploy-checklist.md`.

## 8. Testing

- `risk.py`: unit tests per gate + ordering + dynamic-threshold table (pure, no MT5).
- `kb.py`: synthetic-data tests for grading (R math), retrieval (nearest-neighbour correctness), aggregates, prompt block, lessons versioning.
- `journal` migration: idempotency + backfill test.
- `live_run.py --selftest`: guard refusals (wrong login, missing `LIVE_TRADING`, kill flag set, no AutoTrading) with mocked MT5.
- Existing suites + `tools/no_order_code.sh` + `check_readonly_imports.py` must stay green.

## 9. Failure modes

| Failure | Handling |
|---|---|
| Crash mid-bar / VPS reboot | `last_bar_ts` in `bot_state` prevents re-predicting the same bar; rehydrate open position by magic; Task Scheduler restarts. |
| Duplicate orders | 1-position gate + persisted `last_bar_ts`. |
| Claude quota/refusal | `PredictorUnavailable` → exponential cooldown (persisted), Telegram after threshold. Quiet market ≠ broken predictor. |
| MT5 terminal down | initialize retry loop + Telegram alert. |
| Order rejected (filling/margin) | `pick_filling` + `order_check` first; rejection journaled + Telegram; no naked positions (SL/TP in the same `order_send`). |
| Slippage/requote | `deviation=20` as in demo executor. |

## 10. Non-goals

No ML training on own trades; no auto size-up/martingale; no multi-symbol; no news feed; no vector DB/embeddings; kill switch does not market-close the open position (broker-side SL owns the exit); no dashboard changes beyond what the existing pusher already sends.
