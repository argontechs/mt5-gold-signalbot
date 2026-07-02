"""Assert tests for the Phase-7 READ-ONLY account-snapshot builder + HMAC pusher.

Covers (spec §6.3 / §7.3 / §4.6):
  - build_account_snapshot() emits the exact §6.3 shape from a FAKE mt5, and a known
    broker server-time maps to the expected UTC given a known server_offset;
  - the emitted snapshot passes the dashboard receiver's own validate_snapshot()
    (end-to-end shape parity — skipped only if the receiver can't be imported);
  - the pusher signs the EXACT transmitted bytes, and that signature MATCHES
    dashboard/sign.py make_signature(body, token) for those same bytes (parity with
    the receiver's verifier, which HMACs the raw body);
  - urllib.request.urlopen is mocked to assert the POST carries the right
    X-Signature header over the bytes actually sent, and that a non-200 is handled
    (returns False, never raises).

Runs standalone (`python3 tests/test_snapshot_pusher.py`) AND under pytest — no
MetaTrader5, no pandas, no network.
"""
import hashlib
import hmac
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
# dashboard/ is a bare dir (no package) — put it on the path so `sign`/`server` import.
DASH = os.path.join(ROOT, "dashboard")
if DASH not in sys.path:
    sys.path.insert(0, DASH)

from bot import pusher, snapshot  # noqa: E402

# Prefer the shared signer; replicate its exact construction if it can't be imported.
try:
    from sign import make_signature  # dashboard/sign.py
except Exception:  # pragma: no cover
    def make_signature(body, token):
        if isinstance(token, str):
            token = token.encode("utf-8")
        if isinstance(body, str):
            body = body.encode("utf-8")
        return hmac.new(token, body, hashlib.sha256).hexdigest()

OFFSET = 10800  # broker GMT+3 == 3h ahead of UTC; UTC = broker_ts - OFFSET


# --------------------------------------------------------------------------- fakes
class _Acct:
    login = 1234567
    server = "STMarket-Live"
    currency = "USD"
    trade_allowed = False       # -> read_only_soft True
    balance = 10250.40
    equity = 10180.15
    margin = 220.00
    margin_free = 9960.15
    margin_level = 4627.3
    leverage = 100


class _Row:
    def __init__(self, **k):
        self.__dict__.update(k)


class _FakeMT5:
    POSITION_TYPE_BUY = 0
    DEAL_TYPE_BUY = 0
    DEAL_TYPE_SELL = 1
    DEAL_ENTRY_OUT = 1

    def __init__(self, acct, positions, deals):
        self._acct, self._positions, self._deals = acct, positions, deals

    def account_info(self):
        return self._acct

    def positions_get(self):
        return self._positions

    def history_deals_get(self, a, b):
        return self._deals


def _fake_mt5(acct=None, positions=None, deals=None):
    pos = _Row(ticket=55512345, symbol="XAUUSD.stp", type=0, volume=0.10,
               price_open=2325.40, price_current=2324.70, sl=2318.00, tp=2340.00,
               profit=-7.00, swap=-0.35, time=1719800000)
    # newer OUT deal + older OUT deal (to prove newest-first) + an IN deal (excluded)
    d_new = _Row(ticket=44490011, position_id=55510000, symbol="XAUUSD.stp", type=1,
                 volume=0.10, price=2331.10, profit=18.50, commission=-0.70, swap=-0.20,
                 entry=1, time=1719790000)
    d_old = _Row(ticket=44480000, position_id=55500000, symbol="XAUUSD.stp", type=0,
                 volume=0.20, price=2300.00, profit=12.00, commission=-1.40, swap=0.0,
                 entry=1, time=1719700000)
    d_in = _Row(ticket=44490010, position_id=55510000, symbol="XAUUSD.stp", type=0,
                volume=0.10, price=2312.60, profit=0.0, commission=-0.70, swap=0.0,
                entry=0, time=1719705000)
    return _FakeMT5(acct or _Acct(),
                    positions if positions is not None else [pos],
                    deals if deals is not None else [d_in, d_new, d_old])


# --------------------------------------------------------------------------- snapshot
def test_snapshot_shape_and_utc_offset():
    snap = snapshot.build_account_snapshot(_fake_mt5(), OFFSET)

    # top-level §6.3 keys
    assert set(snap) == {"schema", "timestamp", "push_interval_s",
                         "account", "open_positions", "closed_deals", "realized"}
    assert snap["schema"] == 1
    assert snap["push_interval_s"] == 45
    assert isinstance(snap["timestamp"], int) and snap["timestamp"] > 0

    a = snap["account"]
    assert set(a) == {"login", "server", "currency", "read_only_soft", "balance",
                      "equity", "margin", "margin_free", "margin_level",
                      "floating_pnl", "leverage"}
    assert a["login"] == 1234567 and a["server"] == "STMarket-Live" and a["currency"] == "USD"
    assert a["read_only_soft"] is True
    assert a["margin_free"] == 9960.15 and a["margin_level"] == 4627.3
    assert abs(a["floating_pnl"] - (10180.15 - 10250.40)) < 1e-9   # equity - balance

    op = snap["open_positions"][0]
    assert set(op) == {"ticket", "symbol", "type", "volume", "price_open",
                       "price_current", "sl", "tp", "profit", "swap", "time_open"}
    assert op["type"] == "buy" and op["ticket"] == 55512345
    # KNOWN broker server-time maps to expected UTC via the passed offset
    assert op["time_open"] == 1719800000 - OFFSET

    cds = snap["closed_deals"]
    assert len(cds) == 2                                   # both OUT deals; the IN deal excluded
    assert cds[0]["time_close"] > cds[1]["time_close"]     # newest-first
    assert cds[0]["deal_id"] == 44490011 and cds[0]["type"] == "sell"
    assert cds[0]["time_close"] == 1719790000 - OFFSET     # broker -> UTC
    assert set(cds[0]) == {"deal_id", "position_id", "symbol", "type", "volume",
                           "price", "profit", "commission", "swap", "time_close"}

    r = snap["realized"]
    assert r["window_days"] == 30 and r["deal_count"] == 2
    # sum of (profit + commission + swap) over BOTH out deals
    assert abs(r["realized_pnl"] - ((18.50 - 0.70 - 0.20) + (12.00 - 1.40 + 0.0))) < 1e-9


def test_snapshot_margin_zero_gives_null_level():
    class _A0(_Acct):
        margin = 0.0
    snap = snapshot.build_account_snapshot(_fake_mt5(acct=_A0(), positions=[], deals=[]), OFFSET)
    assert snap["account"]["margin_level"] is None          # null, not 0
    assert snap["open_positions"] == [] and snap["closed_deals"] == []
    assert snap["realized"]["deal_count"] == 0


def test_snapshot_none_account_raises():
    m = _FakeMT5(None, [], [])
    try:
        snapshot.build_account_snapshot(m, OFFSET)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError when account_info() is None")


def test_snapshot_passes_receiver_validation():
    """End-to-end: the built snapshot satisfies the dashboard receiver's schema gate."""
    try:
        import server  # dashboard/server.py
    except Exception:
        return  # receiver not importable in this env — skip the cross-check
    snap = snapshot.build_account_snapshot(_fake_mt5(), OFFSET)
    server.validate_snapshot(snap)  # raises ValueError on any violation


# --------------------------------------------------------------------------- pusher
class _Resp:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _install_urlopen(monkey_state, status=200, boom=None):
    """Patch pusher's urlopen; capture the Request + the exact bytes sent."""
    def fake(req, timeout=None):
        monkey_state["req"] = req
        monkey_state["data"] = req.data
        monkey_state["timeout"] = timeout
        if boom is not None:
            raise boom
        return _Resp(status)
    pusher.urllib.request.urlopen = fake


def test_pusher_signs_exact_bytes_matching_make_signature():
    state = {}
    real = pusher.urllib.request.urlopen
    _install_urlopen(state, status=200)
    try:
        snap = snapshot.build_account_snapshot(_fake_mt5(), OFFSET)
        ok = pusher.push(snap, "https://mt5.example/ingest", "the-token", prev_token="old-token")
        assert ok is True
        req, sent = state["req"], state["data"]

        # signature is over the EXACT bytes transmitted, and matches the shared signer
        assert req.get_header("Content-type") == "application/json"
        assert req.get_header("X-signature") == "sha256=" + make_signature(sent, "the-token")
        assert req.get_header("X-signature-prev") == "sha256=" + make_signature(sent, "old-token")
        assert req.get_header("X-timestamp") is not None
        assert state["timeout"] == pusher.DEFAULT_TIMEOUT_S

        # exactly the receiver's verify step: HMAC the raw body, strip sha256=, compare
        hdr = req.get_header("X-signature")
        assert hdr.startswith("sha256=")
        assert hmac.compare_digest(make_signature(sent, "the-token"), hdr[len("sha256="):])
    finally:
        pusher.urllib.request.urlopen = real


def test_pusher_non_2xx_is_handled():
    state = {}
    real = pusher.urllib.request.urlopen
    _install_urlopen(state, status=500)
    try:
        assert pusher.push({"x": 1}, "https://mt5.example/ingest", "tok") is False  # no raise
    finally:
        pusher.urllib.request.urlopen = real


def test_pusher_transport_error_is_fire_and_forget():
    import urllib.error
    state = {}
    real = pusher.urllib.request.urlopen
    _install_urlopen(state, boom=urllib.error.URLError("dashboard down"))
    try:
        assert pusher.push({"x": 1}, "https://mt5.example/ingest", "tok") is False  # swallowed
    finally:
        pusher.urllib.request.urlopen = real


def test_serialize_is_deterministic_compact_sorted():
    assert pusher.serialize({"b": 2, "a": 1}) == b'{"a":1,"b":2}'


if __name__ == "__main__":
    test_snapshot_shape_and_utc_offset()
    test_snapshot_margin_zero_gives_null_level()
    test_snapshot_none_account_raises()
    test_snapshot_passes_receiver_validation()
    test_pusher_signs_exact_bytes_matching_make_signature()
    test_pusher_non_2xx_is_handled()
    test_pusher_transport_error_is_fire_and_forget()
    test_serialize_is_deterministic_compact_sorted()
    print("test_snapshot_pusher: all assertions passed")
