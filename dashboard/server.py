"""Live-account dashboard receiver + private renderer (stdlib only).

This service mirrors the user's REAL live MT5 account to a private web page. It
holds NO MT5 / order code — it only receives already-built account snapshots
(spec 6.3) pushed from the ForexVPS box, stores the latest one atomically, and
renders it behind auth. Security model per spec 7.3 / 7.5 / 7.8.

Routes
  POST /ingest        the ONLY write path; HMAC-authed, strictly validated.
  GET  /              private dark dashboard (HTTP Basic Auth).
  GET  /api/snapshot  latest snapshot as JSON + {stale, age_sec} (Basic Auth).
  GET  /healthz       unauthenticated liveness (no data).

Everything is configured by env vars (see README). Standard library only, so it
self-tests locally with zero installs and zero VPS.
"""
import base64
import hashlib
import hmac
import html
import json
import math
import os
import tempfile
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sign import make_signature

# ---------------------------------------------------------------------------
# Config (read from env at request time so tests can parameterize freely)
# ---------------------------------------------------------------------------
DEFAULT_STORE = "/Users/brendxn___/Desktop/mt5/dashboard/_data/latest.json"
DEFAULT_PORT = 4319
DEFAULT_MAX_BODY = 65536
DEFAULT_REPLAY_SEC = 120
DEFAULT_STALE_SEC = 120

SCHEMA_VERSION = 1
SYMBOL_ALLOWLIST = {"XAUUSD.stp"}
SIDE_ALLOWLIST = {"buy", "sell"}

# Sane numeric bounds — anything outside is treated as a corrupt/hostile push.
MONEY_MIN, MONEY_MAX = -1e12, 1e12
PRICE_MIN, PRICE_MAX = 0.0, 1e9
VOL_MIN, VOL_MAX = 0.0, 1e6
TS_MAX = 1e11  # unix seconds upper sanity bound (~year 5138)

CSP = (
    "default-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
)


def _env(name, default=None):
    v = os.environ.get(name)
    return v if v not in (None, "") else default


def _int_env(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return int(default)


# ---------------------------------------------------------------------------
# Strict schema validation (raises ValueError on ANY violation → 400)
# ---------------------------------------------------------------------------
def _num(x, lo, hi, name):
    # Reject bools (isinstance(True, int) is True) and non-numbers outright.
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise ValueError("%s not a number" % name)
    xf = float(x)
    if not math.isfinite(xf):
        raise ValueError("%s not finite" % name)
    if not (lo <= xf <= hi):
        raise ValueError("%s out of range" % name)
    return xf


def _int(x, name, lo=0):
    if isinstance(x, bool) or not isinstance(x, int):
        raise ValueError("%s not an int" % name)
    if x < lo:
        raise ValueError("%s below %d" % (name, lo))
    return x


def _str(x, name):
    if not isinstance(x, str) or not x:
        raise ValueError("%s not a non-empty string" % name)
    return x


def _validate_position(p):
    if not isinstance(p, dict):
        raise ValueError("position not an object")
    if p.get("symbol") not in SYMBOL_ALLOWLIST:
        raise ValueError("position symbol not allowed")
    if p.get("type") not in SIDE_ALLOWLIST:
        raise ValueError("position type invalid")
    _int(p.get("ticket"), "ticket")
    _num(p.get("volume"), VOL_MIN, VOL_MAX, "volume")
    _num(p.get("price_open"), PRICE_MIN, PRICE_MAX, "price_open")
    _num(p.get("price_current"), PRICE_MIN, PRICE_MAX, "price_current")
    for k in ("sl", "tp"):
        if p.get(k) is not None:  # SL/TP may be unset (0/None)
            _num(p.get(k), PRICE_MIN, PRICE_MAX, k)
    _num(p.get("profit"), MONEY_MIN, MONEY_MAX, "profit")
    _num(p.get("swap"), MONEY_MIN, MONEY_MAX, "swap")
    _num(p.get("time_open"), 0, TS_MAX, "time_open")


def _validate_deal(d):
    if not isinstance(d, dict):
        raise ValueError("deal not an object")
    if d.get("symbol") not in SYMBOL_ALLOWLIST:
        raise ValueError("deal symbol not allowed")
    if d.get("type") not in SIDE_ALLOWLIST:
        raise ValueError("deal type invalid")
    _int(d.get("deal_id"), "deal_id")
    _int(d.get("position_id"), "position_id")
    _num(d.get("volume"), VOL_MIN, VOL_MAX, "volume")
    _num(d.get("price"), PRICE_MIN, PRICE_MAX, "price")
    _num(d.get("profit"), MONEY_MIN, MONEY_MAX, "profit")
    _num(d.get("commission"), MONEY_MIN, MONEY_MAX, "commission")
    _num(d.get("swap"), MONEY_MIN, MONEY_MAX, "swap")
    _num(d.get("time_close"), 0, TS_MAX, "time_close")


def validate_snapshot(obj, expected_login=None):
    """Strictly validate an account snapshot (spec 6.3). Raises ValueError."""
    if not isinstance(obj, dict):
        raise ValueError("snapshot not an object")
    if obj.get("schema") != SCHEMA_VERSION:
        raise ValueError("schema must be 1")
    _num(obj.get("timestamp"), 0, TS_MAX, "timestamp")
    _num(obj.get("push_interval_s"), 0, 86400, "push_interval_s")

    acct = obj.get("account")
    if not isinstance(acct, dict):
        raise ValueError("account missing")
    login = acct.get("login")
    _int(login, "login")
    if expected_login is not None and str(login) != str(expected_login):
        raise ValueError("account login not expected")
    _str(acct.get("server"), "server")
    _str(acct.get("currency"), "currency")
    for k in ("balance", "equity", "margin", "margin_free", "floating_pnl"):
        _num(acct.get(k), MONEY_MIN, MONEY_MAX, k)
    if acct.get("margin_level") is not None:  # null when margin == 0
        _num(acct.get("margin_level"), 0, 1e9, "margin_level")
    _num(acct.get("leverage"), 0, 1e6, "leverage")
    if "read_only_soft" in acct and not isinstance(acct["read_only_soft"], bool):
        raise ValueError("read_only_soft must be bool")

    ops = obj.get("open_positions")
    if not isinstance(ops, list):
        raise ValueError("open_positions not a list")
    for p in ops:
        _validate_position(p)

    cds = obj.get("closed_deals")
    if not isinstance(cds, list):
        raise ValueError("closed_deals not a list")
    for d in cds:
        _validate_deal(d)

    realized = obj.get("realized")
    if not isinstance(realized, dict):
        raise ValueError("realized missing")
    _num(realized.get("window_days"), 0, 100000, "window_days")
    _num(realized.get("realized_pnl"), MONEY_MIN, MONEY_MAX, "realized_pnl")
    _int(realized.get("deal_count"), "deal_count")
    return obj


# ---------------------------------------------------------------------------
# Store (atomic write, never inside a served static root)
# ---------------------------------------------------------------------------
def store_path():
    return _env("DASH_STORE", DEFAULT_STORE)


def atomic_write(path, obj):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".latest-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)  # atomic on POSIX
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_snapshot():
    try:
        with open(store_path(), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def staleness(snap, stale_sec):
    """Return (stale_bool, age_sec_or_None) from the receiver's own clock."""
    received_at = snap.get("received_at") if isinstance(snap, dict) else None
    if not isinstance(received_at, (int, float)):
        return True, None
    age = time.time() - float(received_at)
    return age > stale_sec, age


# ---------------------------------------------------------------------------
# Rendering (every string field HTML-escaped; served under strict CSP)
# ---------------------------------------------------------------------------
def _money(x):
    try:
        return "{:,.2f}".format(float(x))
    except (TypeError, ValueError):
        return "—"


def _col(v):
    try:
        return "#3ddc84" if float(v) >= 0 else "#ff5c5c"
    except (TypeError, ValueError):
        return "#e6e6e6"


def _fmt_ts(ts):
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        return "—"


def _price(x):
    if x is None:
        return "—"
    try:
        return "{:,.2f}".format(float(x))
    except (TypeError, ValueError):
        return "—"


FOOTER = (
    "Live-account mirror, read-only via investor login (AutoTrading off — soft "
    "check). Snapshots are pushed periodically and may lag the broker; outcome "
    "figures are broker-reported. For personal insight only. This is the user's "
    "own manual trading — not the signal bot's performance."
)

STYLE = """
body{background:#0d0f14;color:#e6e6e6;font:14px/1.5 -apple-system,Segoe UI,sans-serif;margin:0;padding:28px;}
h1{font-size:16px;color:#9aa4b2;font-weight:600;letter-spacing:.5px;margin:0 0 18px;}
.grid{display:flex;gap:16px;flex-wrap:wrap;margin-bottom:22px;}
.card{background:#161a22;border:1px solid #222836;border-radius:12px;padding:16px 20px;}
.big{font-size:28px;font-weight:700;}
.label{font-size:11px;color:#7d8794;text-transform:uppercase;letter-spacing:.8px;}
.muted{color:#7d8794;}
table{width:100%;border-collapse:collapse;font-size:13px;margin-top:8px;}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid #1e2430;}
th{color:#7d8794;font-weight:500;font-size:11px;text-transform:uppercase;}
.tag{display:inline-block;padding:2px 8px;border-radius:6px;background:#1e2430;color:#9aa4b2;font-size:11px;}
.stale{background:#3a0d0d;border:1px solid #ff5c5c;color:#ff9a9a;padding:14px 18px;border-radius:10px;
       font-weight:700;margin-bottom:22px;letter-spacing:.3px;}
.section{margin-bottom:22px;}
""".strip()


def render_page(snap, stale, age_sec, stale_sec):
    esc = html.escape
    if not isinstance(snap, dict):
        body = ('<div class="stale">NO SNAPSHOT RECEIVED YET</div>'
                '<p class="muted">Waiting for the first push to <code>/ingest</code>.</p>')
        return _wrap(body)

    acct = snap.get("account", {}) if isinstance(snap.get("account"), dict) else {}
    realized = snap.get("realized", {}) if isinstance(snap.get("realized"), dict) else {}
    positions = snap.get("open_positions") or []
    deals = snap.get("closed_deals") or []

    banner = ""
    if stale:
        age_txt = ("%d s" % int(age_sec)) if age_sec is not None else "unknown"
        banner = ('<div class="stale">STALE — last accepted push %s ago (threshold %d s). '
                  'Figures below may not reflect the live account.</div>'
                  % (esc(age_txt), stale_sec))

    ro = acct.get("read_only_soft")
    ro_badge = ('<span class="tag">AutoTrading off (soft check)</span>'
                if ro else '<span class="tag">read-only status unknown</span>')

    fpnl = acct.get("floating_pnl", 0)
    rpnl = realized.get("realized_pnl", 0)
    header = """
<h1>LIVE ACCOUNT MIRROR — {login} @ {server} ({ccy}) {ro}</h1>
<div class="grid">
  <div class="card"><div class="label">Balance</div><div class="big">{bal}</div></div>
  <div class="card"><div class="label">Equity</div><div class="big">{eq}</div></div>
  <div class="card"><div class="label">Floating P&amp;L</div><div class="big" style="color:{fcol}">{fpnl}</div></div>
  <div class="card"><div class="label">Margin level</div><div class="big">{ml}</div></div>
  <div class="card"><div class="label">Free margin</div><div class="big">{fm}</div></div>
  <div class="card"><div class="label">Realized P&amp;L ({wd}d)</div><div class="big" style="color:{rcol}">{rpnl}</div></div>
</div>""".format(
        login=esc(str(acct.get("login", "—"))),
        server=esc(str(acct.get("server", "—"))),
        ccy=esc(str(acct.get("currency", "—"))),
        ro=ro_badge,
        bal=_money(acct.get("balance")),
        eq=_money(acct.get("equity")),
        fcol=_col(fpnl), fpnl=_money(fpnl),
        ml=("%.1f%%" % acct["margin_level"]) if isinstance(acct.get("margin_level"), (int, float)) else "—",
        fm=_money(acct.get("margin_free")),
        wd=esc(str(realized.get("window_days", "—"))),
        rcol=_col(rpnl), rpnl=_money(rpnl),
    )

    prows = ""
    for p in positions:
        if not isinstance(p, dict):
            continue
        prows += ("<tr><td>{sym}</td><td>{side}</td><td>{vol}</td><td>{po}</td>"
                  "<td>{pc}</td><td>{sl}</td><td>{tp}</td>"
                  "<td style='color:{pcol}'>{pnl}</td><td>{swap}</td><td>{t}</td></tr>").format(
            sym=esc(str(p.get("symbol", "—"))), side=esc(str(p.get("type", "—"))),
            vol=_price(p.get("volume")), po=_price(p.get("price_open")),
            pc=_price(p.get("price_current")), sl=_price(p.get("sl")), tp=_price(p.get("tp")),
            pcol=_col(p.get("profit")), pnl=_money(p.get("profit")),
            swap=_money(p.get("swap")), t=_fmt_ts(p.get("time_open")))
    if not prows:
        prows = "<tr><td colspan=10 class=muted>no open positions</td></tr>"

    deals_sorted = sorted(
        [d for d in deals if isinstance(d, dict)],
        key=lambda d: d.get("time_close", 0) if isinstance(d.get("time_close"), (int, float)) else 0,
        reverse=True,
    )
    drows = ""
    for d in deals_sorted:
        drows += ("<tr><td>{t}</td><td>{sym}</td><td>{side}</td><td>{vol}</td>"
                  "<td>{price}</td><td style='color:{pcol}'>{pnl}</td>"
                  "<td>{comm}</td><td>{swap}</td></tr>").format(
            t=_fmt_ts(d.get("time_close")), sym=esc(str(d.get("symbol", "—"))),
            side=esc(str(d.get("type", "—"))), vol=_price(d.get("volume")),
            price=_price(d.get("price")), pcol=_col(d.get("profit")),
            pnl=_money(d.get("profit")), comm=_money(d.get("commission")),
            swap=_money(d.get("swap")))
    if not drows:
        drows = "<tr><td colspan=8 class=muted>no closed trades in window</td></tr>"

    body = """{banner}{header}
<div class="section card"><div class="label">Open positions</div>
<table><tr><th>Symbol</th><th>Side</th><th>Vol</th><th>Open</th><th>Current</th>
<th>SL</th><th>TP</th><th>P&amp;L</th><th>Swap</th><th>Opened (UTC)</th></tr>{prows}</table></div>
<div class="section card"><div class="label">Recent closed trades — realized {rpnl} over {n} deals</div>
<table><tr><th>Closed (UTC)</th><th>Symbol</th><th>Side</th><th>Vol</th><th>Price</th>
<th>P&amp;L</th><th>Commission</th><th>Swap</th></tr>{drows}</table></div>""".format(
        banner=banner, header=header, prows=prows, drows=drows,
        rpnl=_money(realized.get("realized_pnl")),
        n=esc(str(realized.get("deal_count", 0))))
    return _wrap(body)


def _wrap(body):
    return ("""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="20"><title>Live Account Mirror</title>
<style>%s</style></head><body>
%s
<p class="muted" style="margin-top:20px;max-width:820px">%s</p>
</body></html>""" % (STYLE, body, html.escape(FOOTER)))


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "mt5dash/1.0"
    # HTTP/1.0 → connection closes per response; unread bodies on early
    # rejects (413/415) never leak into the next request.
    protocol_version = "HTTP/1.0"

    # --- response helpers --------------------------------------------------
    def _respond(self, code, body, ctype, extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code, obj):
        self._respond(code, json.dumps(obj), "application/json; charset=utf-8")

    def _auth_challenge(self):
        self._respond(401, "authentication required", "text/plain; charset=utf-8",
                      extra={"WWW-Authenticate": 'Basic realm="mt5 dashboard"'})

    def _authed(self):
        user = _env("DASH_USER")
        phash = _env("DASH_PASS_HASH")
        if not user or not phash:  # unconfigured → deny (fail closed)
            return False
        hdr = self.headers.get("Authorization", "")
        if not hdr.startswith("Basic "):
            return False
        try:
            raw = base64.b64decode(hdr[6:]).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return False
        if ":" not in raw:
            return False
        u, p = raw.split(":", 1)
        got_hash = hashlib.sha256(p.encode("utf-8")).hexdigest()
        # Evaluate both before AND-ing so a wrong username can't short-circuit.
        user_ok = hmac.compare_digest(u, user)
        pass_ok = hmac.compare_digest(got_hash, phash)
        return user_ok and pass_ok

    # --- routing -----------------------------------------------------------
    def do_POST(self):
        if self.path.split("?", 1)[0] != "/ingest":
            self._json(404, {"error": "not found"})
            return
        self._ingest()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            self._respond(200, "ok", "text/plain; charset=utf-8")
            return
        if path in ("/", "/dashboard"):
            if not self._authed():
                self._auth_challenge()
                return
            snap = load_snapshot()
            stale_sec = _int_env("DASH_STALE_SEC", DEFAULT_STALE_SEC)
            stale, age = staleness(snap, stale_sec) if snap else (True, None)
            self._respond(200, render_page(snap, stale, age, stale_sec),
                          "text/html; charset=utf-8")
            return
        if path == "/api/snapshot":
            if not self._authed():
                self._auth_challenge()
                return
            snap = load_snapshot()
            stale_sec = _int_env("DASH_STALE_SEC", DEFAULT_STALE_SEC)
            if snap is None:
                self._json(200, {"snapshot": None, "stale": True, "age_sec": None})
                return
            stale, age = staleness(snap, stale_sec)
            out = dict(snap)
            out["stale"] = stale
            out["age_sec"] = age
            self._json(200, out)
            return
        self._json(404, {"error": "not found"})

    # --- the one write path ------------------------------------------------
    def _ingest(self):
        max_body = _int_env("DASH_MAX_BODY", DEFAULT_MAX_BODY)

        # (1) body-size cap — reject before reading/HMACing (DoS guard).
        try:
            length = int(self.headers.get("Content-Length", ""))
        except (TypeError, ValueError):
            self._json(411, {"error": "length required"})
            return
        if length < 0 or length > max_body:
            self._json(413, {"error": "payload too large"})
            return

        # (2) Content-Type gate.
        ctype = (self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower())
        if ctype != "application/json":
            self._json(415, {"error": "unsupported media type"})
            return

        # Read the RAW body (bounded).
        body = self.rfile.read(length)
        if len(body) > max_body:
            self._json(413, {"error": "payload too large"})
            return

        # (3) HMAC over raw bytes vs each valid token (primary + prev).
        sig = self.headers.get("X-Signature", "")
        if sig.startswith("sha256="):
            sig = sig[len("sha256="):]
        tokens = [t for t in (_env("DASH_PUSH_TOKEN"), _env("DASH_PUSH_TOKEN_PREV")) if t]
        authed = False
        for tok in tokens:
            if hmac.compare_digest(make_signature(body, tok), sig):
                authed = True
                break
        if not authed:
            self._json(401, {"error": "bad signature"})
            return

        # (4) parse + strict schema validation.
        try:
            obj = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._json(400, {"error": "invalid json"})
            return
        try:
            validate_snapshot(obj, _env("DASH_EXPECTED_LOGIN"))
        except ValueError:
            self._json(400, {"error": "invalid snapshot"})
            return

        # (5) replay window — reject snapshots generated too long ago.
        replay_sec = _int_env("DASH_REPLAY_SEC", DEFAULT_REPLAY_SEC)
        now = time.time()
        if now - float(obj["timestamp"]) > replay_sec:
            self._json(401, {"error": "stale generated_at"})
            return

        # (6) stamp received_at (server clock) + atomic store.
        obj["received_at"] = now
        atomic_write(store_path(), obj)
        self._json(200, {"ok": True})

    # Never echo token/body/URL query into logs.
    def log_message(self, *args):
        return


def make_server(port=0):
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    port = _int_env("DASH_PORT", DEFAULT_PORT)
    httpd = make_server(port)
    print("Dashboard receiver on http://127.0.0.1:%d  (store=%s)"
          % (httpd.server_address[1], store_path()))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.shutdown()


if __name__ == "__main__":
    main()
