"""Telegram command replies for the LIVE bot — polled from the live loop, ~1 reply/min.

Order-free: no MT5 order code; /status reads account state via callables the loop injects.
Safety properties:
- Only TELEGRAM_CHAT_ID is obeyed; every other chat is silently ignored.
- Commands older than STALE_SEC are ignored, so a restart replaying the getUpdates backlog
  can never execute an old /resume against a freshly tripped kill flag.
- The very first poll records the backlog high-water mark and obeys NOTHING from it.
- Any Telegram/network failure returns quietly — the trading loop must never notice.
"""
import json
import os
import time
import urllib.parse
import urllib.request

from bot import journal, kb, risk
from bot.notify import send_telegram

STALE_SEC = 300.0
OFFSET_KEY = "tg_update_offset"


def _api(method, params, timeout=10):
    token = os.environ.get("TELEGRAM_TOKEN", "")
    if not token:
        return None
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = urllib.parse.urlencode(params).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None  # network/API failure must never break the trading loop


def poll_updates(con):
    """One short poll of getUpdates. Returns fresh update dicts; persists the offset.
    First-ever poll drains the pending backlog silently (persist offset, obey nothing)."""
    offset = journal.get_state(con, OFFSET_KEY)
    params = {"timeout": 0}
    if offset is not None:
        params["offset"] = int(offset) + 1
    resp = _api("getUpdates", params)
    if not resp or not resp.get("ok"):
        return []
    updates = resp.get("result", [])
    if updates:
        journal.set_state(con, OFFSET_KEY, updates[-1]["update_id"])
    if offset is None and updates:
        return []  # first poll: backlog drained, not obeyed
    return updates


def handle_command(text, ctx):
    """Pure command -> reply-string mapping (None = not for us / unknown, stay silent).
    ctx: con, login, and zero-arg callables equity/floating/open_positions/realized_today."""
    con = ctx["con"]
    stripped = (text or "").strip()
    if not stripped.startswith("/"):
        return None
    cmd = stripped.split()[0].lower().split("@")[0]  # tolerate /status@BotName

    if cmd == "/status":
        kill = journal.get_state(con, "kill_flag", "0")
        kill_line = f"kill_flag: {kill}"
        if kill == "1":
            kill_line += f" ({journal.get_state(con, 'kill_reason', '?')})"
        return ("\U0001F4CA LIVE status\n"
                f"equity ${ctx['equity']():.2f} · floating ${ctx['floating']():+.2f}\n"
                f"today ${ctx['realized_today']():+.2f} (cap -${risk.DAILY_CAP_USD:.0f})\n"
                f"open bot positions: {ctx['open_positions']()}\n"
                f"{kill_line}\n"
                f"conf_min: {journal.get_state(con, 'conf_min', str(risk.BASE_CONF))}\n"
                f"last decision: {journal.get_state(con, 'last_decision', 'none yet')}")

    if cmd == "/stats":
        s = journal.stats(con, account_login=ctx["login"])
        return (f"\U0001F4C8 live: {s['closed_trades']} closed · win {s['win_rate']:.0f}% · "
                f"total ${s['total_pnl']:+.2f} · avg ${s['avg_pnl']:+.2f} · "
                f"open {s['open_trades']}")

    if cmd == "/pause":
        reason = stripped[len("/pause"):].strip() or "paused via telegram"
        journal.set_state(con, "kill_flag", "1")
        journal.set_state(con, "kill_reason", reason)
        return f"⏸ paused — kill flag set ({reason}). /resume to clear."

    if cmd == "/resume":
        journal.set_state(con, "kill_flag", "0")
        return ("▶ resumed — kill flag cleared. "
                "(Re-trips automatically within a minute if equity is under the floor.)")

    if cmd == "/lessons":
        return "\U0001F9E0 " + (kb.latest_lessons(con)
                                or "no lessons yet (first distillation after 10 closed trades)")

    if cmd == "/why":
        row = con.execute(
            "SELECT ts, direction, conf, sl_usd, tp_usd, reasoning FROM predictions "
            "ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return "\U0001F914 no predictions yet"
        ts, direction, conf, sl, tp, why = row
        when = time.strftime("%m-%d %H:%M", time.gmtime(ts))
        return (f"\U0001F914 last look {when} UTC: {direction} conf{conf:.0f} "
                f"SL${sl:.0f}/TP${tp:.0f}\n"
                f"why: {(why or '')[:300]}\n"
                f"outcome: {journal.get_state(con, 'last_decision', '?')}")

    if cmd in ("/help", "/start"):
        return "commands: /status /stats /pause [reason] /resume /lessons /why /help"

    return None


def process(con, ctx):
    """Poll once and answer fresh, authorized commands. Called every loop pass."""
    chat = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not chat:
        return
    now = time.time()
    for u in poll_updates(con):
        msg = u.get("message") or {}
        if str((msg.get("chat") or {}).get("id")) != str(chat):
            continue
        if now - float(msg.get("date", 0)) > STALE_SEC:
            continue
        reply = handle_command(msg.get("text", ""), ctx)
        if reply:
            send_telegram(reply)
