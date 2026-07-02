"""HMAC-SHA256 request signing shared by the pusher (ForexVPS) and the receiver.

`make_signature(body_bytes, token)` is the single source of truth for how the
X-Signature header is computed: HMAC-SHA256 over the EXACT raw body bytes that
are transmitted, keyed by the shared push token, rendered as lowercase hex.

Signing the serialized bytes once (and HMACing those same raw bytes on the
receiver before any JSON parse) avoids the re-serialization mismatch that would
otherwise 401 every push (spec 7.3).
"""
import hashlib
import hmac


def make_signature(body_bytes, token):
    """Return HMAC-SHA256 hexdigest of `body_bytes` under `token`.

    Both arguments accept str or bytes; str is UTF-8 encoded.
    """
    if isinstance(token, str):
        token = token.encode("utf-8")
    if isinstance(body_bytes, str):
        body_bytes = body_bytes.encode("utf-8")
    return hmac.new(token, body_bytes, hashlib.sha256).hexdigest()
