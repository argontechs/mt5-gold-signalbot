"""Assert-based tests for the live-account dashboard receiver.

Spins the real stdlib server on an ephemeral loopback port in a background
thread and drives it over HTTP with urllib. Uses DUMMY tokens/creds and a temp
DASH_STORE — no secrets, no VPS, no network beyond loopback.

Run:  python3 dashboard/test_receiver.py
"""
import base64
import copy
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# --- dummy config, set BEFORE importing/using the server (env read per req) ---
STORE_DIR = tempfile.mkdtemp(prefix="mt5dash-test-")
STORE = os.path.join(STORE_DIR, "latest.json")
TOKEN = "dummy-primary-token-DO-NOT-USE"
TOKEN_PREV = "dummy-previous-token-DO-NOT-USE"
USER = "admin"
PASSWORD = "s3cret-dummy"
PASS_HASH = hashlib.sha256(PASSWORD.encode()).hexdigest()

os.environ.update({
    "DASH_STORE": STORE,
    "DASH_PUSH_TOKEN": TOKEN,
    "DASH_PUSH_TOKEN_PREV": TOKEN_PREV,
    "DASH_USER": USER,
    "DASH_PASS_HASH": PASS_HASH,
    "DASH_REPLAY_SEC": "120",
    "DASH_STALE_SEC": "120",
    "DASH_MAX_BODY": "65536",
})
os.environ.pop("DASH_EXPECTED_LOGIN", None)

import server  # noqa: E402
from sign import make_signature  # noqa: E402

BASE_URL = None  # set once server starts


def valid_snapshot(**over):
    snap = {
        "schema": 1,
        "timestamp": int(time.time()),
        "push_interval_s": 45,
        "account": {
            "login": 1234567, "server": "STMarket-Live", "currency": "USD",
            "read_only_soft": True, "balance": 10250.40, "equity": 10180.15,
            "margin": 220.00, "margin_free": 9960.15, "margin_level": 4627.3,
            "floating_pnl": -70.25, "leverage": 100,
        },
        "open_positions": [
            {"ticket": 55512345, "symbol": "XAUUSD.stp", "type": "buy", "volume": 0.10,
             "price_open": 2325.40, "price_current": 2324.70, "sl": 2318.00, "tp": 2340.00,
             "profit": -7.00, "swap": -0.35, "time_open": int(time.time()) - 3600},
        ],
        "closed_deals": [
            {"deal_id": 44490011, "position_id": 55510000, "symbol": "XAUUSD.stp",
             "type": "sell", "volume": 0.10, "price": 2331.10, "profit": 18.50,
             "commission": -0.70, "swap": -0.20, "time_close": int(time.time()) - 7200},
        ],
        "realized": {"window_days": 30, "realized_pnl": 342.15, "deal_count": 27},
    }
    snap.update(over)
    return snap


def body_of(snap):
    return json.dumps(snap).encode("utf-8")


def post_ingest(body, sig=None, ctype="application/json"):
    headers = {}
    if ctype is not None:
        headers["Content-Type"] = ctype
    if sig is not None:
        headers["X-Signature"] = sig
    req = urllib.request.Request(BASE_URL + "/ingest", data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def get(path, auth=None):
    req = urllib.request.Request(BASE_URL + path, method="GET")
    if auth is not None:
        u, p = auth
        tok = base64.b64encode(("%s:%s" % (u, p)).encode()).decode()
        req.add_header("Authorization", "Basic " + tok)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


# --------------------------------------------------------------------------
TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


@test
def signed_ok_writes_store():
    if os.path.exists(STORE):
        os.remove(STORE)
    snap = valid_snapshot()
    body = body_of(snap)
    code, _ = post_ingest(body, make_signature(body, TOKEN))
    assert code == 200, code
    assert os.path.exists(STORE), "store file not written"
    with open(STORE) as f:
        stored = json.load(f)
    assert stored["account"]["login"] == 1234567
    assert "received_at" in stored, "received_at not stamped"


@test
def no_signature_401():
    body = body_of(valid_snapshot())
    code, _ = post_ingest(body, sig=None)
    assert code == 401, code


@test
def bad_signature_401():
    body = body_of(valid_snapshot())
    code, _ = post_ingest(body, sig="deadbeef")
    assert code == 401, code


@test
def prev_token_200_rotation():
    body = body_of(valid_snapshot())
    code, _ = post_ingest(body, make_signature(body, TOKEN_PREV))
    assert code == 200, code


@test
def oversized_413():
    os.environ["DASH_MAX_BODY"] = "100"
    try:
        snap = valid_snapshot()
        body = body_of(snap)  # comfortably > 100 bytes
        assert len(body) > 100
        code, _ = post_ingest(body, make_signature(body, TOKEN))
        assert code == 413, code
    finally:
        os.environ["DASH_MAX_BODY"] = "65536"


@test
def wrong_content_type_415():
    body = body_of(valid_snapshot())
    code, _ = post_ingest(body, make_signature(body, TOKEN), ctype="text/plain")
    assert code == 415, code


@test
def schema_not_1_400():
    snap = valid_snapshot(schema=2)
    body = body_of(snap)
    code, _ = post_ingest(body, make_signature(body, TOKEN))
    assert code == 400, code


@test
def any_symbol_accepted_200():
    # account mirror shows ALL symbols the user trades, not just gold
    snap = valid_snapshot()
    snap["open_positions"][0]["symbol"] = "EURUSD"
    body = body_of(snap)
    code, _ = post_ingest(body, make_signature(body, TOKEN))
    assert code == 200, code


@test
def invalid_symbol_type_400():
    # a non-string symbol is still rejected
    snap = valid_snapshot()
    snap["open_positions"][0]["symbol"] = 12345
    body = body_of(snap)
    code, _ = post_ingest(body, make_signature(body, TOKEN))
    assert code == 400, code


@test
def out_of_range_money_400():
    snap = valid_snapshot()
    snap["account"]["balance"] = 1e15  # beyond MONEY_MAX
    body = body_of(snap)
    code, _ = post_ingest(body, make_signature(body, TOKEN))
    assert code == 400, code


@test
def non_finite_money_400():
    # NaN can't be json.dumps'd by default without allow_nan; craft raw bytes.
    raw = b'{"schema":1,"timestamp":0,"push_interval_s":45,"account":{"login":1,' \
          b'"server":"x","currency":"USD","balance":NaN,"equity":0,"margin":0,' \
          b'"margin_free":0,"floating_pnl":0,"margin_level":null,"leverage":100},' \
          b'"open_positions":[],"closed_deals":[],' \
          b'"realized":{"window_days":30,"realized_pnl":0,"deal_count":0}}'
    code, _ = post_ingest(raw, make_signature(raw, TOKEN))
    assert code == 400, code


@test
def missing_key_400():
    snap = valid_snapshot()
    del snap["account"]
    body = body_of(snap)
    code, _ = post_ingest(body, make_signature(body, TOKEN))
    assert code == 400, code


@test
def expected_login_mismatch_400():
    os.environ["DASH_EXPECTED_LOGIN"] = "9999999"
    try:
        snap = valid_snapshot()  # login 1234567 != 9999999
        body = body_of(snap)
        code, _ = post_ingest(body, make_signature(body, TOKEN))
        assert code == 400, code
    finally:
        os.environ.pop("DASH_EXPECTED_LOGIN", None)


@test
def stale_generated_at_401():
    snap = valid_snapshot(timestamp=int(time.time()) - 10000)
    body = body_of(snap)
    code, _ = post_ingest(body, make_signature(body, TOKEN))
    assert code == 401, code


@test
def get_root_without_auth_401():
    code, _, headers = get("/")
    assert code == 401, code
    assert "WWW-Authenticate" in headers, headers


@test
def get_root_with_auth_renders_balance():
    snap = valid_snapshot()
    body = body_of(snap)
    assert post_ingest(body, make_signature(body, TOKEN))[0] == 200
    code, page, _ = get("/", auth=(USER, PASSWORD))
    assert code == 200, code
    text = page.decode()
    assert "10,250.40" in text, "balance not rendered"
    assert "Balance" in text


@test
def wrong_password_401():
    code, _, _ = get("/", auth=(USER, "wrong-password"))
    assert code == 401, code


@test
def xss_string_field_escaped():
    snap = valid_snapshot()
    snap["account"]["server"] = "<script>alert(1)</script>"
    body = body_of(snap)
    assert post_ingest(body, make_signature(body, TOKEN))[0] == 200
    code, page, _ = get("/", auth=(USER, PASSWORD))
    assert code == 200, code
    text = page.decode()
    assert "<script>alert(1)</script>" not in text, "raw script leaked (stored XSS)"
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text, "field not html-escaped"


@test
def api_snapshot_requires_auth():
    code, _, headers = get("/api/snapshot")
    assert code == 401, code
    assert "WWW-Authenticate" in headers


@test
def api_snapshot_fresh_not_stale():
    snap = valid_snapshot()
    body = body_of(snap)
    assert post_ingest(body, make_signature(body, TOKEN))[0] == 200
    code, payload, _ = get("/api/snapshot", auth=(USER, PASSWORD))
    assert code == 200, code
    data = json.loads(payload)
    assert data["stale"] is False, data["stale"]
    assert data["age_sec"] is not None and data["age_sec"] < 60


@test
def api_snapshot_reports_stale_when_old():
    # Write a store file directly with an old received_at.
    snap = valid_snapshot()
    snap["received_at"] = time.time() - 10000
    server.atomic_write(STORE, snap)
    code, payload, _ = get("/api/snapshot", auth=(USER, PASSWORD))
    assert code == 200, code
    data = json.loads(payload)
    assert data["stale"] is True, data
    assert data["age_sec"] > 120


@test
def healthz_unauthenticated_200():
    code, body, _ = get("/healthz")
    assert code == 200, code
    assert body == b"ok", body


@test
def csp_and_no_store_headers_present():
    snap = valid_snapshot()
    body = body_of(snap)
    assert post_ingest(body, make_signature(body, TOKEN))[0] == 200
    code, _, headers = get("/", auth=(USER, PASSWORD))
    assert "Content-Security-Policy" in headers, headers
    assert headers.get("Cache-Control") == "no-store", headers
    assert headers.get("X-Frame-Options") == "DENY", headers


def main():
    global BASE_URL
    httpd = server.make_server(0)
    port = httpd.server_address[1]
    BASE_URL = "http://127.0.0.1:%d" % port
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    time.sleep(0.1)

    passed = 0
    failed = 0
    try:
        for fn in TESTS:
            try:
                fn()
                print("PASS  %s" % fn.__name__)
                passed += 1
            except AssertionError as e:
                print("FAIL  %s -> %r" % (fn.__name__, e))
                failed += 1
            except Exception as e:  # noqa: BLE001
                print("ERROR %s -> %r" % (fn.__name__, e))
                failed += 1
    finally:
        httpd.shutdown()

    print("\n%d passed, %d failed (of %d)" % (passed, failed, len(TESTS)))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
