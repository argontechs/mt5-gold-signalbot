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
