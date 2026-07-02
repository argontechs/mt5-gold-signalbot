# Signal Bot + Live Dashboard — Deploy Checklist

**Status as of overnight build:** ALL local code is built and self-tested (16/16 test groups + gates green). Nothing below has been deployed — deployment needs your hands (secrets, VPS steps, DNS) and a few decisions.

Two safety invariants hold in code and must stay true: the signal bot is **read-only and contains no order code** (proven by `tools/no_order_code.sh` + `tools/check_readonly_imports.py`), and the demo bot's **`ALLOW_LIVE=False`** (never trades real money).

---

## 0. Decisions I need from you first (I did NOT guess these)

1. **Dashboard stack** — I built it in **Python stdlib** (`dashboard/server.py`, zero deps, 22 tests pass). Keep it (recommended — runs as a tiny systemd service behind CloudPanel's nginx), or port to Node to match your pm2 apps? *Default: keep Python.*
2. **Broker commission** — is `XAUUSD.stp` on STMarket **spread-only** (no commission)? If so `SIGNAL_COMMISSION_RT=0` (default). If it charges per-lot commission, give me the round-trip $/lot so net-R is honest.
3. **Dashboard login** — Basic Auth over HTTPS (built). Pick a username + a strong passphrase; you'll store its SHA-256 as `DASH_PASS_HASH` (I'll show the one-liner). Never commit it.
4. **Signal tuning** — keep `CONF_MIN=60`, 24h horizon, **no daily cap** for v1 (gathers hit-rate data), or set a max signals/day? *Default: keep as-is.*

---

## A. ForexVPS (Windows) — signal bot + demo-bot pinning

- [ ] **Copy the updated `bot/` + `tools/` to the VPS** (Desktop\bot). New/changed: `signalbot.py, signal_core.py, llm_budget.py, snapshot.py, pusher.py, score_predictions.py, pricing.py, mt5read.py, journal.py, predictor.py, run.py, preflight.py`, and `tools/`.
- [ ] **Create `bot\.env`** (NOT committed) with:
  - `SIGNAL_MT5_PATH=C:\MT5-Live\terminal64.exe`
  - `TELEGRAM_TOKEN=…`  `TELEGRAM_CHAT_ID=…`
  - `SIGNAL_SYMBOLS=XAUUSD`  `SIGNAL_COMMISSION_RT=0`  (or your real per-lot RT)
  - `SIGNAL_DB=C:\Users\Administrator\Desktop\bot\signals.db`  (absolute)
  - Dashboard push: `DASH_PUSH_URL=https://mt5.argontechs.dev/ingest`  `DASH_PUSH_TOKEN=<shared secret>`
- [ ] **Pin the demo bot (activates Phase 8 — your call):** set `DEMO_MT5_PATH=C:\Program Files\MetaTrader 5\terminal64.exe` and `DEMO_EXPECTED_LOGIN=109093085`, then restart the demo bot (`py -m bot.run`). It now attaches only to the demo terminal and hard-exits if it ever sees another account. *(Leave the env vars unset = unchanged behavior.)*
- [ ] **Start the signal bot:** `py -m bot.signalbot`. Confirm it prints `account #30157 … READ-ONLY ✓`, `XAUUSD.stp`, and a Telegram startup ping arrives.
- [ ] **Auto-start on boot (Phase 9):** Task Scheduler "At log on" of a dedicated auto-logon user, launching both terminals + both bots in the interactive session. Restart-on-failure on. *(Do this once behavior is confirmed.)*

## B. argontechs.dev (Hostinger / CloudPanel) — dashboard

- [ ] **DNS:** Hostinger DNS Manager → add `A` record `mt5 → 72.62.195.87`.
- [ ] **CloudPanel site** for `mt5.argontechs.dev` → issue Let's Encrypt TLS.
- [ ] **Deploy `dashboard/`**; run `server.py` as a **systemd service** bound to `127.0.0.1:4319` with env: `DASH_PUSH_TOKEN=<same shared secret as the VPS>`, `DASH_USER`, `DASH_PASS_HASH=<sha256 of your passphrase>`, `DASH_STORE=/var/lib/mt5dash/latest.json` (outside every web root), `DASH_EXPECTED_LOGIN=30157`.
- [ ] **nginx (CloudPanel vhost):** `proxy_pass http://127.0.0.1:4319;`, add `client_max_body_size 64k;`, and `deny` on any path exposing `/var/lib/mt5dash`. `/ingest` reachable, store never served statically.
- [ ] **Acceptance curls:** unsigned→401, bad-sig→401, oversized→413, wrong-type→415, malformed→400, stale→401, signed-ok→200; `GET /` without creds→401, with creds→200.

## C. Wire + verify end-to-end

- [ ] Signal bot pushes a snapshot → dashboard `/ingest` returns 200 → `mt5.argontechs.dev` shows your **live** balance/equity/positions, with a STALE banner if pushes stop.
- [ ] Watch for the first Telegram signal (only fires on a fresh ≥60% setup — may be quiet for a while; that's correct).

## Safety invariants (must remain true)
- Signal bot: read-only investor login + no order code. Never trades.
- Demo bot: `ALLOW_LIVE=False`. Never trades real money.
- Secrets (Telegram token, push token, investor password, dash passphrase) live only in `.env` / systemd env — never in git.
- Shared Claude budget (`bot/llm_budget.py`) reserves capacity for the demo bot before the signal bot may call `claude -p`.

## Rollback
- Stop the signal bot: it's read-only, so stopping it changes nothing on any account.
- Unset `DEMO_MT5_PATH`/`DEMO_EXPECTED_LOGIN` to revert the demo bot to prior behavior.
- The dashboard is a separate box; stopping it doesn't touch trading.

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
- Before first start: check `bot_journal.db` for stale `status='open'` rows from the demo era
  (`SELECT ticket, account_login FROM trades WHERE status='open'`) and reconcile (close them
  in the journal manually) so the live bot never adopts them.
- The Task Scheduler runner should set `PYTHONIOENCODING=utf-8` (emoji/em-dash in console
  output on cp1252 redirects).
