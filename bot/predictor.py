"""LLM predictor — turns a live gold snapshot into a trade call via the `claude` CLI
(your Claude subscription, no API key). Prices are shown relative to current price so the
model reasons from pattern, not from recalling gold's real price history.
"""
import json
import os
import re
import shutil
import subprocess

LOOKBACK = 24


def claude_cmd():
    """Find the claude CLI without depending on PATH (installer puts it in ~/.local/bin)."""
    for p in (os.path.expanduser(r"~\.local\bin\claude.exe"),
              os.path.expanduser("~/.local/bin/claude")):
        if os.path.exists(p):
            return p
    return shutil.which("claude") or "claude"

KB = ("Forex knowledge you may use: trend-following (EMA 9/21/50 alignment; ADX>25 = trend), "
      "breakouts of recent highs/lows, RSI mean-reversion (>70 overbought / <30 oversold), "
      "momentum, support/resistance, session timing. Gold trends but is noisy intraday. "
      "Only take a trade when the setup is genuinely clear; otherwise return NONE.")


class PredictorUnavailable(Exception):
    """The predictor could not produce a verdict because the `claude` CLI failed as a
    transport (non-zero exit, TimeoutExpired, or a recognizable rate-limit/refusal in
    stderr). This is DISTINCT from a clean run that simply found no confident setup —
    that returns None/FLAT ("no signal"). Callers drive the exponential LLM cooldown
    (§4.1a) off this exception so quota can recover; a quiet market must never be
    mistaken for a broken predictor.
    """


# Substrings that mark stderr as a transport throttle/refusal rather than a quiet
# market. Matched case-insensitively against the CLI's stderr only.
_UNAVAILABLE_MARKERS = (
    "rate limit", "rate-limit", "ratelimit",
    "usage limit", "quota", "429", "too many requests",
    "overloaded", "capacity", "try again later",
    "service unavailable", "503", "403", "forbidden",
    "refused", "refusal",
)


def _looks_unavailable(stderr):
    """True when stderr reads like a throttle/refusal (not a quiet market)."""
    s = (stderr or "").lower()
    return any(m in s for m in _UNAVAILABLE_MARKERS)


def _short(text, n=200):
    """Truncate CLI output for exception/log messages (keeps them small; no secrets
    are interpolated — only the CLI's own stderr text, trimmed)."""
    s = " ".join((text or "").split())
    return s[:n]


def build_snapshot(df):
    """df: recent bars (>=LOOKBACK+1) with Close/High/Low + ema_fast/ema_slow/rsi/atr/adx.
    Returns (snapshot_text, current_price)."""
    d = df.iloc[-(LOOKBACK + 1):]
    e = float(d["Close"].iloc[-1])
    r = d.iloc[-1]
    closes = ", ".join(f"{c - e:+.1f}" for c in d["Close"].values)
    txt = (f"XAUUSD H1 snapshot (all prices are OFFSETS from current price = 0.0):\n"
           f"last {len(d)} hourly closes: {closes}\n"
           f"EMA9 {r.ema_fast - e:+.1f}, EMA21 {r.ema_slow - e:+.1f}, "
           f"RSI {r.rsi:.0f}, ATR {r.atr:.1f}, ADX {r.adx:.0f}\n"
           f"recent 24h high {d['High'].max() - e:+.1f}, low {d['Low'].min() - e:+.1f}")
    return txt, e


def _parse(out):
    m = re.search(r'\{.*?"dir".*?\}', out, re.S)
    if not m:
        return None
    try:
        j = json.loads(m.group(0))
        direction = str(j["dir"]).upper()
        if direction not in ("BUY", "SELL", "NONE"):
            return None
        return dict(direction=direction, conf=float(j.get("conf", 50)),
                    sl_usd=abs(float(j.get("sl_usd", 0) or 0)),
                    tp_usd=abs(float(j.get("tp_usd", 0) or 0)),
                    why=str(j.get("why", ""))[:300])
    except Exception:
        return None


def _build_prompt(snapshot, kb_block=""):
    mid = f"\n\n{kb_block}" if kb_block else ""
    return (f"You are an expert forex trader. {KB}\n\n{snapshot}{mid}\n\n"
            "Predict the next ~24 hours. Reply with ONLY one JSON object, no other text:\n"
            '{"dir":"BUY"|"SELL"|"NONE","conf":0-100,"sl_usd":number,"tp_usd":number,"why":"one short sentence"}')


def predict(snapshot, timeout=180, kb_block=""):
    """Call the Claude CLI (subscription) for a trade call. Returns dict or None.

    Lenient legacy path: swallows any failure and returns None. Prefer guarded_predict()
    for the live signal bot so a CLI failure is distinguishable from a quiet market (§4.1a).
    """
    try:
        out = subprocess.run([claude_cmd(), "-p", _build_prompt(snapshot, kb_block)], capture_output=True,
                             text=True, timeout=timeout).stdout
    except Exception:
        return None
    return _parse(out)


def guarded_predict(snapshot, timeout=180, kb_block=""):
    """§4.1a call path — the one the live signal bot uses.

    Returns the parsed trade call (dict) or None/FLAT for a *clean* run that simply found
    no confident setup ("no signal"). RAISES PredictorUnavailable when the CLI failed as a
    transport — non-zero returncode, subprocess.TimeoutExpired, or a recognizable
    rate-limit/refusal in stderr — so the caller can increment its consecutive-failure
    counter and drive the exponential LLM cooldown. A quiet market (None) is never
    conflated with a broken predictor (raise).
    """
    try:
        proc = subprocess.run([claude_cmd(), "-p", _build_prompt(snapshot, kb_block)], capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise PredictorUnavailable(f"claude CLI timed out after {timeout}s") from e
    except OSError as e:                       # CLI missing / not launchable == unavailable
        raise PredictorUnavailable(f"claude CLI could not be launched: {e}") from e
    if proc.returncode != 0:
        raise PredictorUnavailable(
            f"claude CLI exited {proc.returncode}: {_short(proc.stderr)}")
    if _looks_unavailable(proc.stderr):
        raise PredictorUnavailable(f"claude CLI throttled/refused: {_short(proc.stderr)}")
    return _parse(proc.stdout)               # clean run: dict, or None/FLAT == "no signal"


if __name__ == "__main__":  # offline self-checks (subprocess is mocked; no real CLI call)
    # --- existing parse self-check (unchanged, must still pass) ---
    ok = _parse('noise before {"dir":"BUY","conf":70,"sl_usd":8,"tp_usd":16,"why":"EMA up"} noise after')
    assert ok["direction"] == "BUY" and ok["tp_usd"] == 16.0, ok
    assert _parse('{"dir":"NONE","conf":20,"sl_usd":0,"tp_usd":0,"why":"unclear"}')["direction"] == "NONE"
    assert _parse("no json here") is None
    assert _parse('{"dir":"MAYBE"}') is None
    print("predictor parse self-check OK:", ok)

    # --- §4.1a: PredictorUnavailable (transport failure) vs None/FLAT ("no signal") ---
    # subprocess.run is monkeypatched throughout so NO real `claude` process is spawned.
    class _FakeCompleted:
        def __init__(self, returncode=0, stdout="", stderr=""):
            self.returncode, self.stdout, self.stderr = returncode, stdout, stderr

    _real_run = subprocess.run

    def _raises(exc):
        raise exc

    try:
        # 1) non-zero exit -> PredictorUnavailable
        subprocess.run = lambda *a, **k: _FakeCompleted(returncode=1, stdout="", stderr="boom")
        try:
            guarded_predict("snap")
            raise AssertionError("non-zero exit must raise PredictorUnavailable")
        except PredictorUnavailable:
            pass

        # 2) subprocess.TimeoutExpired -> PredictorUnavailable
        subprocess.run = lambda *a, **k: _raises(subprocess.TimeoutExpired("claude", k.get("timeout", 1)))
        try:
            guarded_predict("snap", timeout=1)
            raise AssertionError("timeout must raise PredictorUnavailable")
        except PredictorUnavailable:
            pass

        # 3) rate-limit/refusal in stderr -> PredictorUnavailable (even if stdout has JSON)
        subprocess.run = lambda *a, **k: _FakeCompleted(
            returncode=0, stdout='{"dir":"BUY","conf":90,"sl_usd":5,"tp_usd":10,"why":"x"}',
            stderr="Error: rate limit exceeded (429), please try again later")
        try:
            guarded_predict("snap")
            raise AssertionError("rate-limit stderr must raise PredictorUnavailable")
        except PredictorUnavailable:
            pass

        # 4) missing CLI (OSError) -> PredictorUnavailable
        subprocess.run = lambda *a, **k: _raises(FileNotFoundError("claude"))
        try:
            guarded_predict("snap")
            raise AssertionError("unlaunchable CLI must raise PredictorUnavailable")
        except PredictorUnavailable:
            pass

        # 5) clean run, no parseable JSON -> None ("no signal"), NOT raised
        subprocess.run = lambda *a, **k: _FakeCompleted(
            returncode=0, stdout="market looks unclear, sitting this one out", stderr="")
        assert guarded_predict("snap") is None, "clean-but-empty parse must return None, not raise"

        # 6) clean run, explicit NONE verdict -> dict(direction=NONE) == a clean 'no signal'
        subprocess.run = lambda *a, **k: _FakeCompleted(
            returncode=0, stdout='{"dir":"NONE","conf":10,"sl_usd":0,"tp_usd":0,"why":"flat"}', stderr="")
        r = guarded_predict("snap")
        assert r is not None and r["direction"] == "NONE", r

        # 7) clean run, confident BUY -> parsed dict returned unchanged
        subprocess.run = lambda *a, **k: _FakeCompleted(
            returncode=0, stdout='{"dir":"BUY","conf":72,"sl_usd":8,"tp_usd":16,"why":"trend up"}', stderr="")
        r = guarded_predict("snap")
        assert r["direction"] == "BUY" and r["conf"] == 72.0, r
    finally:
        subprocess.run = _real_run

    print("predictor §4.1a unavailable-vs-no-signal self-check OK")
