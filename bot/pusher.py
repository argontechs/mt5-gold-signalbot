"""HMAC-signed snapshot pusher (ForexVPS -> dashboard) — READ-ONLY, NEVER trades.

`push(snapshot_dict, url, token, prev_token=None)`:

  1. Serializes the dict to bytes ONCE (deterministic, compact JSON).
  2. Computes X-Signature = HMAC-SHA256(token, THOSE EXACT BYTES), hex — signing the
     exact bytes that are transmitted, not a re-serialization (review-#2 MED, §7.3).
     This is the identical construction as dashboard/sign.py `make_signature`, so the
     receiver, which HMACs the RAW body before any JSON parse, verifies with no
     re-serialization mismatch.
  3. POSTs via urllib with `Content-Type: application/json`, `X-Signature: sha256=<hex>`,
     and `X-Timestamp` (replay window, §7.3). During a key-rotation overlap `prev_token`
     is signed into `X-Signature-Prev` so a receiver holding either secret can verify.
  4. Inspects the HTTP status and returns True only on 2xx; logs and returns False on
     non-2xx or any transport error. It is FIRE-AND-FORGET (≈10 s timeout, never raises)
     so a dead or slow dashboard can never stall signal generation (§7.3).

Privacy: the token and the body are NEVER logged (only a status code / exception type).
This module holds NO order-placement code and no broker-login call-site (the merge gate
tools/no_order_code.sh scans it) — it imports stdlib only.
"""
import hashlib
import hmac
import json
import logging
import time
import urllib.error
import urllib.request

log = logging.getLogger("mt5.pusher")

DEFAULT_TIMEOUT_S = 10   # §7.3 fire-and-forget cap so a dead dashboard never stalls the bot


def _sign(body, token):
    """HMAC-SHA256 hexdigest of `body` (bytes) under `token` — identical to dashboard/sign.py."""
    if isinstance(token, str):
        token = token.encode("utf-8")
    if isinstance(body, str):
        body = body.encode("utf-8")
    return hmac.new(token, body, hashlib.sha256).hexdigest()


def serialize(snapshot_dict):
    """Serialize the snapshot to the EXACT bytes that will be signed and transmitted."""
    return json.dumps(snapshot_dict, separators=(",", ":"), sort_keys=True).encode("utf-8")


def push(snapshot_dict, url, token, prev_token=None, timeout=DEFAULT_TIMEOUT_S):
    """Sign-and-POST the snapshot. Returns True on 2xx, else False (never raises)."""
    body = serialize(snapshot_dict)                       # serialize ONCE
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "mt5-pusher/1.0")   # default 'Python-urllib' is WAF-blocked by some proxies
    req.add_header("X-Signature", "sha256=" + _sign(body, token))   # sign the EXACT bytes sent
    req.add_header("X-Timestamp", str(int(time.time())))
    if prev_token:
        req.add_header("X-Signature-Prev", "sha256=" + _sign(body, prev_token))

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None)
            if status is None:
                status = resp.getcode()
            if 200 <= int(status) < 300:
                return True
            log.warning("push: dashboard returned non-2xx status %s", status)  # no token/body
            return False
    except urllib.error.HTTPError as ex:
        log.warning("push: dashboard HTTP error %s", ex.code)                   # no token/body
        return False
    except Exception as ex:  # URLError, timeout, socket errors — fire-and-forget
        log.warning("push: send failed (%s)", type(ex).__name__)                # no token/body
        return False


# ---------------------------------------------------------------------------
# Standalone self-check (no network): signature parity + fire-and-forget on error.
#   python3 bot/pusher.py
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    body = serialize({"b": 2, "a": 1})
    # deterministic + compact + key-sorted
    assert body == b'{"a":1,"b":2}', body
    # signing the EXACT bytes == the shared make_signature construction
    tok = "s3cr3t-token"
    assert _sign(body, tok) == hmac.new(tok.encode(), body, hashlib.sha256).hexdigest()

    class _Resp:
        def __init__(self, status):
            self.status = status

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    captured = {}

    def _fake_urlopen(req, timeout=None):
        captured["req"] = req
        captured["data"] = req.data
        return _Resp(captured.pop("_status", 200))

    _real = urllib.request.urlopen
    urllib.request.urlopen = _fake_urlopen
    try:
        assert push({"x": 1}, "https://mt5.example/ingest", tok, prev_token="old") is True
        req = captured["req"]
        sent = captured["data"]
        assert req.get_header("Content-type") == "application/json"
        assert req.get_header("X-signature") == "sha256=" + _sign(sent, tok)
        assert req.get_header("X-signature-prev") == "sha256=" + _sign(sent, "old")
        assert req.get_header("X-timestamp") is not None

        # non-2xx is handled: returns False, does not raise
        captured["_status"] = 500
        assert push({"x": 1}, "https://mt5.example/ingest", tok) is False

        # transport error is swallowed (fire-and-forget)
        def _boom(req, timeout=None):
            raise urllib.error.URLError("dashboard down")
        urllib.request.urlopen = _boom
        assert push({"x": 1}, "https://mt5.example/ingest", tok) is False
    finally:
        urllib.request.urlopen = _real

    print("pusher self-check OK — signs exact bytes, non-2xx & errors handled, never raises")
