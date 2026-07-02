# Live-account dashboard (receiver + private renderer)

A **stdlib-only** (`http.server`, `json`, `hmac`, `hashlib`, `html`, `urllib`)
web service that mirrors the user's **real live MT5 account** to a private page.
It holds **no MT5 / order code** — it only *receives* account snapshots pushed
from the ForexVPS box, stores the latest one atomically, and renders it behind
auth. This is a **local reference build**: it self-tests with zero installs and
zero VPS.

> This dashboard shows the user's **own manual trading**, not the signal bot's
> performance. It must never be publicly readable.

## Files

| File | Purpose |
|---|---|
| `server.py` | The service: `/ingest`, `/`, `/api/snapshot`, `/healthz`. |
| `sign.py` | `make_signature(body_bytes, token)` — HMAC-SHA256 hexdigest, shared by the pusher and tests. |
| `test_receiver.py` | Assert-based tests (ephemeral port, dummy creds, temp store). |

## Run locally

```bash
# from the repo root
export DASH_PUSH_TOKEN="$(python3 -c 'import secrets;print(secrets.token_hex(32))')"
export DASH_USER="admin"
export DASH_PASS_HASH="$(python3 -c 'import hashlib,getpass;print(hashlib.sha256(getpass.getpass().encode()).hexdigest())')"
python3 dashboard/server.py            # → http://127.0.0.1:4319
```

Push a test snapshot (signed):

```bash
BODY='{"schema":1,"timestamp":'"$(date +%s)"',"push_interval_s":45,
"account":{"login":1234567,"server":"STMarket-Live","currency":"USD",
"read_only_soft":true,"balance":10250.40,"equity":10180.15,"margin":220,
"margin_free":9960.15,"margin_level":4627.3,"floating_pnl":-70.25,"leverage":100},
"open_positions":[],"closed_deals":[],
"realized":{"window_days":30,"realized_pnl":342.15,"deal_count":27}}'
SIG=$(python3 -c "import sys,os;sys.path.insert(0,'dashboard');from sign import make_signature;print(make_signature(sys.argv[1],os.environ['DASH_PUSH_TOKEN']))" "$BODY")
curl -s -X POST http://127.0.0.1:4319/ingest \
  -H 'Content-Type: application/json' -H "X-Signature: $SIG" --data "$BODY"
```

Then open `http://127.0.0.1:4319/` (Basic Auth) or `curl -u admin:PASS
http://127.0.0.1:4319/api/snapshot`.

## Run the tests

```bash
cd /Users/brendxn___/Desktop/mt5 && python3 dashboard/test_receiver.py
```

## Environment variables

| Var | Default | Meaning |
|---|---|---|
| `DASH_PORT` | `4319` | Loopback port to bind. |
| `DASH_STORE` | `dashboard/_data/latest.json` | Snapshot store path. **Keep it OUTSIDE every served static root.** |
| `DASH_PUSH_TOKEN` | — (required) | Shared secret for `/ingest` HMAC. |
| `DASH_PUSH_TOKEN_PREV` | — (optional) | Previous token, accepted during zero-drop rotation. |
| `DASH_EXPECTED_LOGIN` | — (optional) | If set, `account.login` must match, else `400`. |
| `DASH_USER` | — (required) | Basic-Auth username for `/` and `/api/snapshot`. |
| `DASH_PASS_HASH` | — (required) | `sha256(password)` hex; verified with `compare_digest`. |
| `DASH_MAX_BODY` | `65536` | Max `/ingest` body bytes → `413` if exceeded. |
| `DASH_REPLAY_SEC` | `120` | Reject snapshots whose `timestamp` is older than this → `401`. |
| `DASH_STALE_SEC` | `120` | `now − received_at` above this → **STALE** banner / `stale:true`. |

## `/ingest` — the only write path (enforced in this exact order)

1. **Body-size cap** (`DASH_MAX_BODY`) → `413` — rejected before the body is
   read or HMACed (DoS guard).
2. **Content-Type** must be `application/json` → `415` otherwise.
3. **HMAC-SHA256** of the **raw** body vs `X-Signature`, tried against
   `DASH_PUSH_TOKEN` then `DASH_PUSH_TOKEN_PREV` with `hmac.compare_digest` →
   `401` if none match.
4. **Strict schema validation** (`schema == 1`, expected login if set, symbol
   allowlist `{XAUUSD.stp}`, all money/number fields finite and in range,
   required keys present) → `400` on any violation.
5. **Replay window** — `timestamp` older than `DASH_REPLAY_SEC` → `401`.
6. Stamp `received_at` (server clock) and **atomically** write the snapshot
   (temp file + `os.replace`).

The token and body are never echoed into logs.

## Snapshot shape

Matches spec **§6.3** exactly: `schema`, `timestamp`, `push_interval_s`,
`account{login,server,currency,read_only_soft,balance,equity,margin,
margin_free,margin_level,floating_pnl,leverage}`, `open_positions[]`,
`closed_deals[]`, `realized{window_days,realized_pnl,deal_count}`. Staleness is
computed from the receiver's own `received_at`, never the pusher's `timestamp`.

## Security / defense in depth

The store file is **never** served via any static/file route — only through the
authenticated `GET /api/snapshot` handler. Every snapshot string field is
`html.escape`d before render, under a strict `Content-Security-Policy`
(`default-src 'none'`, no remote scripts). All responses carry `X-Frame-Options:
DENY`, `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`,
`Cache-Control: no-store`.

In **production** the app sits behind nginx/CloudPanel, which independently
enforces the same guarantees (belt-and-suspenders):

- `client_max_body_size 64k;` caps the body **before** the app (spec §7.8).
- `location /data { deny all; return 404; }` denies the data path.
- TLS + HSTS + Basic Auth at the proxy; `/ingest` exempt from page auth (its own
  token) and rate-limited; app bound to `127.0.0.1`.

The app enforces the body cap, auth, and the deny-by-default routing itself too,
so a proxy misconfiguration cannot expose account data.

> Add `dashboard/_data/` to `.gitignore` — it holds real account snapshots and
> must never be committed.
