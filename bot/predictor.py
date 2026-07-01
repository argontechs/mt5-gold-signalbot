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


def predict(snapshot, timeout=180):
    """Call the Claude CLI (subscription) for a trade call. Returns dict or None."""
    prompt = (f"You are an expert forex trader. {KB}\n\n{snapshot}\n\n"
              "Predict the next ~24 hours. Reply with ONLY one JSON object, no other text:\n"
              '{"dir":"BUY"|"SELL"|"NONE","conf":0-100,"sl_usd":number,"tp_usd":number,"why":"one short sentence"}')
    try:
        out = subprocess.run([claude_cmd(), "-p", prompt], capture_output=True,
                             text=True, timeout=timeout).stdout
    except Exception:
        return None
    return _parse(out)


if __name__ == "__main__":  # offline parse self-check (no CLI call)
    ok = _parse('noise before {"dir":"BUY","conf":70,"sl_usd":8,"tp_usd":16,"why":"EMA up"} noise after')
    assert ok["direction"] == "BUY" and ok["tp_usd"] == 16.0, ok
    assert _parse('{"dir":"NONE","conf":20,"sl_usd":0,"tp_usd":0,"why":"unclear"}')["direction"] == "NONE"
    assert _parse("no json here") is None
    assert _parse('{"dir":"MAYBE"}') is None
    print("predictor parse self-check OK:", ok)
