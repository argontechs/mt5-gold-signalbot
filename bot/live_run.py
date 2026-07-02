"""LIVE trading loop (spec §6) — real money, so every start is triple-gated:
pinned terminal path + pinned login + explicit LIVE_TRADING=YES + REAL account + AutoTrading.

Decision path per new closed H1 bar:
  budget -> snapshot + KB block -> guarded_predict -> journal+capture -> risk gates ->
  place_order(0.03, magic 770427) -> journal(account_login=30157) -> Telegram.
Maintenance every poll: close-sync + R grading + kill-switch + daily cap + lessons distillation.
The LLM is advisory; bot/risk.py gates are the authority. Run ON THE VPS.
"""
import os
import subprocess
import sys
import time

if __name__ == "__main__" and __package__ in (None, ""):
    # allow `python3 bot/live_run.py` to resolve the `bot` package (same pattern as signalbot.py)
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot import journal, kb, risk
from bot.notify import send_telegram
from bot.predictor import (PredictorUnavailable, build_snapshot, claude_cmd,
                           guarded_predict)

SYMBOL_PREFERRED = "XAUUSD"
MAGIC = 770427                      # live magic — demo was 770426, never mix
LIVE_LOGIN = 30157                  # pinned live account (must match LIVE_EXPECTED_LOGIN,
                                     # verified dynamically against the env var at startup)
POLL_SEC = 60
LLM_COOLDOWN_BASE, LLM_COOLDOWN_MAX = 60.0, 1800.0


def _env(env=None):
    e = env if env is not None else os.environ
    return (e.get("LIVE_MT5_PATH", ""), e.get("LIVE_EXPECTED_LOGIN", ""),
            e.get("LIVE_TRADING", ""))


def startup_checks(mt5, env=None):
    """All-or-nothing startup guards (spec §6). Returns the resolved symbol."""
    path, login, flag = _env(env)
    if not path:
        raise SystemExit("REFUSING TO START: LIVE_MT5_PATH is not set (must pin the terminal).")
    if not login:
        raise SystemExit("REFUSING TO START: LIVE_EXPECTED_LOGIN is not set.")
    if flag != "YES":
        raise SystemExit("REFUSING TO START: LIVE_TRADING must be exactly 'YES'.")
    if not mt5.initialize(path=path):
        raise SystemExit(f"initialize({path}) failed: terminal not reachable")
    acct = mt5.account_info()
    if str(acct.login) != login.strip():
        raise SystemExit(f"REFUSING TO START: connected account #{acct.login} != "
                         f"LIVE_EXPECTED_LOGIN {login}.")
    if login.strip() != str(LIVE_LOGIN):
        raise SystemExit(f"REFUSING TO START: LIVE_EXPECTED_LOGIN {login} != pinned "
                         f"LIVE_LOGIN {LIVE_LOGIN} — journal/cap accounting would mislabel "
                         f"trades.")
    if acct.trade_mode != mt5.ACCOUNT_TRADE_MODE_REAL:
        raise SystemExit(f"REFUSING TO START: account #{acct.login} is not a REAL account.")
    if not mt5.terminal_info().trade_allowed:
        raise SystemExit("REFUSING TO START: AutoTrading is OFF in the terminal — enable it "
                         "(toolbar button + Options > Expert Advisors).")
    from bot.mt5read import resolve_symbol      # lazy: pandas-heavy
    sym = resolve_symbol(mt5, SYMBOL_PREFERRED)
    if not mt5.symbol_select(sym, True):
        raise SystemExit(f"symbol_select({sym}) failed")
    return sym


def realized_today(con, login, now_ts):
    day_start = (int(now_ts) // 86_400) * 86_400          # UTC midnight
    return con.execute(
        "SELECT COALESCE(SUM(pnl),0) FROM trades WHERE status='closed' "
        "AND account_login=? AND ts_close>=?", (login, day_start)).fetchone()[0]


def open_positions(mt5, sym):
    return sum(1 for p in (mt5.positions_get(symbol=sym) or []) if p.magic == MAGIC)


def floating_pnl(mt5, sym):
    return sum(p.profit for p in (mt5.positions_get(symbol=sym) or []) if p.magic == MAGIC)


def spread_points(mt5, sym):
    info, tick = mt5.symbol_info(sym), mt5.symbol_info_tick(sym)
    if not info or not tick or not getattr(info, "point", 0):
        return 10_000.0                                    # unreadable -> fail the gate
    return (tick.ask - tick.bid) / info.point


def _bars_for_scoring(df):
    return [{"ts": ix.timestamp(), "close": float(c)} for ix, c in df["Close"].items()]


def check_kill_switch(mt5, con, send=send_telegram):
    """Equity floor (spec §4 gate 2). Sets the persistent flag ONCE; manual re-enable only
    (tools/enable_live.py). The open position, if any, rides its broker-side SL/TP."""
    eq = mt5.account_info().equity
    if eq < risk.EQUITY_FLOOR_USD and journal.get_state(con, "kill_flag") != "1":
        journal.set_state(con, "kill_flag", "1")
        journal.set_state(con, "kill_reason", f"equity {eq:.2f} < {risk.EQUITY_FLOOR_USD}")
        send(f"🛑 KILL SWITCH: equity ${eq:.2f} < ${risk.EQUITY_FLOOR_USD:.0f}. "
             f"No new trades until you run tools/enable_live.py clear.")


def assert_single_instance(con, now, stale_after=3 * POLL_SEC):
    """Refuse to start a second live_run against the same journal. A fresh heartbeat
    (written < stale_after seconds ago) means another instance is presumed alive — two
    instances placing orders/reading the daily cap off the same DB would double-trade and
    corrupt the cap accounting. Absent or stale -> claim the heartbeat and proceed."""
    ts = journal.get_state(con, "instance_heartbeat_ts")
    if ts is not None and now - float(ts) < stale_after:
        raise SystemExit(f"another live_run appears active (heartbeat {now - float(ts):.0f}s "
                         f"ago < {stale_after:.0f}s) — refusing to start a second instance.")
    journal.set_state(con, "instance_heartbeat_ts", now)


def decide_and_trade(mt5, con, sym, df, budget, send=send_telegram,
                     run_predict=guarded_predict, place=None, now_ts=None):
    """One closed bar's full decision path. Returns an outcome tag (journaled upstream).
    `now_ts` is injectable so tests aren't hostage to the wall clock (rollover gate)."""
    from bot import executor                                # lazy: order code
    place = place or executor.place_order
    now = now_ts or time.time()

    cooldown = float(journal.get_state(con, "llm_cooldown_until", "0"))
    if now < cooldown:
        return "cooldown"
    if not budget.acquire("live"):
        return "budget"

    snap, price = build_snapshot(df)
    feats = kb.features_from(df, spread_points(mt5, sym), now)
    bars = _bars_for_scoring(df)
    block = kb.kb_block(con, feats, bars)
    try:
        call = run_predict(snap, kb_block=block)
    except PredictorUnavailable as ex:
        fails = int(journal.get_state(con, "llm_fails", "0")) + 1
        journal.set_state(con, "llm_fails", fails)
        journal.set_state(con, "llm_cooldown_until",
                          now + min(LLM_COOLDOWN_BASE * 2 ** fails, LLM_COOLDOWN_MAX))
        if fails >= 3:
            send(f"⚠ predictor unavailable x{fails}: {ex}")
        return "unavailable"
    journal.set_state(con, "llm_fails", "0")

    pid = journal.log_prediction(
        con, call["direction"] if call else "NONE", call["conf"] if call else 0,
        call["sl_usd"] if call else 0, call["tp_usd"] if call else 0,
        call["why"] if call else "", snap, ref_price=price, ref_ts=now)
    kb.capture(con, pid, feats, kb_block=block, ts=now)
    if not call or call["direction"] not in ("BUY", "SELL"):
        return "no_call"

    prev_conf = int(journal.get_state(con, "conf_min", str(risk.BASE_CONF)))
    conf_min = risk.dynamic_conf_min(kb.recent_hit_rate(con, bars), prev=prev_conf)
    journal.set_state(con, "conf_min", conf_min)

    sess = kb.session_name(feats["hour_utc"])
    bad_bucket = (f"{sess}:{call['direction']}" if risk.blocked_bucket(
        call["direction"], sess, kb.bucket_hit_rates(con, bars)) else None)

    recent = con.execute(
        "SELECT pnl, ts_close FROM trades WHERE status='closed' AND account_login=? "
        "ORDER BY ts_close DESC LIMIT ?", (LIVE_LOGIN, risk.LOSS_STREAK_N)).fetchall()
    streak = risk.loss_streak_paused([r[0] for r in recent],
                                     recent[0][1] if recent else 0, now)
    atr = df["atr"]
    low_vol = not (float(atr.iloc[-1]) > float(atr.iloc[-21:-1].mean()))

    ok, reason = risk.check_gates(
        kill_flag=journal.get_state(con, "kill_flag") == "1",
        equity=mt5.account_info().equity,
        realized_today=realized_today(con, LIVE_LOGIN, now),
        floating=floating_pnl(mt5, sym),
        open_positions=open_positions(mt5, sym),
        spread_pts=spread_points(mt5, sym),
        call=call, conf_min=conf_min, hour_utc=feats["hour_utc"], bad_bucket=bad_bucket,
        loss_streak=streak, low_vol=low_vol)
    if not ok:
        print(f"[live] gate rejected: {reason} ({call['direction']} conf{call['conf']:.0f})")
        if reason == "daily_cap" and journal.get_state(con, "daily_cap_day") != str(int(now // 86_400)):
            journal.set_state(con, "daily_cap_day", int(now // 86_400))
            send(f"⏸ daily loss cap ${risk.DAILY_CAP_USD:.0f} hit — no new trades until "
                 f"next UTC day.")
        return f"gate:{reason}"

    ticket, entry = place(sym, call["direction"], risk.LOTS,
                          call["sl_usd"], call["tp_usd"], MAGIC)
    if not ticket:
        send(f"❌ LIVE order rejected: {entry}")
        return "gate:order_rejected"
    from bot.pricing import sl_tp_prices
    sl, tp = sl_tp_prices(call["direction"], entry, call["sl_usd"], call["tp_usd"])
    journal.open_trade(con, pid, sym, call["direction"], risk.LOTS, entry, sl, tp,
                       ticket, ts=now, account_login=LIVE_LOGIN)
    send(f"📈 LIVE {call['direction']} {risk.LOTS} {sym} @ {entry:.2f} "
         f"SL {sl:.2f} TP {tp:.2f} (conf {call['conf']:.0f}≥{conf_min}) — {call['why'][:80]}")
    return "traded"


def _run_claude(prompt, timeout):
    try:
        return subprocess.run([claude_cmd(), "-p", prompt], capture_output=True,
                              text=True, timeout=timeout).stdout
    except Exception:
        return ""


def poll_maintenance(mt5, con, sym, send=send_telegram, run_cli=_run_claude, budget=None):
    """Every-poll upkeep: close-sync, grade + notify closed trades, kill switch, lessons.

    All open-ticket lookups (here and in executor.sync_closed) are scoped to LIVE_LOGIN so a
    stale demo-era 'open' row (different account_login) is never adopted-closed or Telegramed
    as a LIVE result — it just sits there for manual reconciliation (deploy-checklist)."""
    from bot import executor
    before = {r[0] for r in con.execute(
        "SELECT ticket FROM trades WHERE status='open' AND account_login=?",
        (LIVE_LOGIN,)).fetchall()}
    executor.sync_closed(con, journal, MAGIC, sym, account_login=LIVE_LOGIN)
    for tk in before - {r[0] for r in con.execute(
            "SELECT ticket FROM trades WHERE status='open' AND account_login=?",
            (LIVE_LOGIN,)).fetchall()}:
        row = con.execute(
            "SELECT t.pnl, t.lots, p.sl_usd FROM trades t LEFT JOIN predictions p "
            "ON p.id=t.pred_id WHERE t.ticket=?", (tk,)).fetchone()
        if row:
            r = kb.grade_r(row[0], row[2], row[1])
            r_txt = f"{r:+.1f}R" if r is not None else "n/a R"   # NULL sl_usd -> grade_r None
            s = journal.stats(con, account_login=LIVE_LOGIN)
            send(f"{'✅' if row[0] > 0 else '❌'} LIVE closed #{tk}: ${row[0]:+.2f} "
                 f"({r_txt})\nlive so far: {s['closed_trades']} closed, "
                 f"${s['total_pnl']:+.2f}, win {s['win_rate']:.0f}%")
    check_kill_switch(mt5, con, send)
    # Persisted backoff: a failing/empty distill (e.g. no decision_context rows yet) must not
    # burn one budget.acquire("live") slot every 60s poll while should_distill stays True.
    now = time.time()
    backoff_until = float(journal.get_state(con, "distill_backoff_until", "0"))
    if (kb.should_distill(con) and now >= backoff_until
            and (budget is None or budget.acquire("live"))):
        if kb.distill(con, run_cli):
            send("🧠 lessons updated from the last 10 closed trades")
        else:
            journal.set_state(con, "distill_backoff_until", now + 3600)


def main():
    import MetaTrader5 as mt5
    from bot.llm_budget import default_budget
    from bot.mt5read import recent_df

    sym = startup_checks(mt5)
    con = journal.connect()
    journal.ensure_kb_tables(con)
    assert_single_instance(con, time.time())
    budget = default_budget()
    send_telegram(f"🚀 LIVE bot started: #{LIVE_LOGIN} {sym}, {risk.LOTS} lots, "
                  f"daily cap ${risk.DAILY_CAP_USD:.0f}, floor ${risk.EQUITY_FLOOR_USD:.0f}, "
                  f"magic {MAGIC} — /help for commands")
    from bot import telegram_commands
    tg_ctx = {"con": con, "login": LIVE_LOGIN,
              "equity": lambda: mt5.account_info().equity,
              "floating": lambda: floating_pnl(mt5, sym),
              "open_positions": lambda: open_positions(mt5, sym),
              "realized_today": lambda: realized_today(con, LIVE_LOGIN, time.time())}
    errors = 0
    while True:
        try:
            journal.set_state(con, "instance_heartbeat_ts", time.time())
            telegram_commands.process(con, tg_ctx)   # answer /status etc.; never raises past _api
            # poll_maintenance (close-sync) MUST run BEFORE the new-bar decision below: it
            # syncs any position MT5 closed while the bot was down/since the last poll into
            # the journal as status='closed', so decide_and_trade's realized_today (the daily
            # cap gate) sees that loss. Running the decision first would let a same-day loss
            # from a stale 'open' row hide from the $50 cap. This ordering also preserves
            # poll_maintenance's own before/after ticket diff used for close notifications —
            # do NOT add a second sync inside decide_and_trade, it would eat that diff.
            poll_maintenance(mt5, con, sym, budget=budget)
            df = recent_df(mt5, sym)
            if df is not None:
                bar_ts = str(df.index[-1].timestamp())
                if journal.get_state(con, "last_bar_ts") != bar_ts:   # crash-safe dedup
                    journal.set_state(con, "last_bar_ts", bar_ts)
                    tag = decide_and_trade(mt5, con, sym, df, budget)
                    journal.set_state(con, "last_decision", f"{df.index[-1]} -> {tag}")
                    print(f"[live] {df.index[-1]} -> {tag}")
            errors = 0
        except Exception as ex:
            errors += 1
            print("[live] loop error:", ex)
            if errors == 5:
                send_telegram(f"⚠ LIVE bot: 5 consecutive loop errors, last: {ex}")
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        # guard refusals with a stub mt5 — no MetaTrader5, no orders
        class _A:
            login, trade_mode, equity = 30157, 0, 390.0

        class _M:
            ACCOUNT_TRADE_MODE_REAL = 0

            def initialize(self, path=None):
                return True

            def account_info(self):
                return _A()

        env = {"LIVE_MT5_PATH": "", "LIVE_EXPECTED_LOGIN": "30157", "LIVE_TRADING": "YES"}
        try:
            startup_checks(_M(), env)
            raise AssertionError("must refuse empty LIVE_MT5_PATH")
        except SystemExit:
            pass
        env["LIVE_MT5_PATH"] = "x"
        env["LIVE_TRADING"] = "yes"                      # case-sensitive: must refuse
        try:
            startup_checks(_M(), env)
            raise AssertionError("must refuse LIVE_TRADING != 'YES'")
        except SystemExit:
            pass
        print("live_run guard self-check OK")
    else:
        main()
