"""Deterministic pre-trade gates for the LIVE bot (spec §4). Pure stdlib, no MT5.

These gates are the primary safety system: the LLM (and its lessons) is advisory ONLY —
nothing in this module reads LLM output except the call sanity gate, and no lesson text
can alter a constant. First failing gate wins; every rejection reason is journaled upstream.
"""

LOTS = 0.03
DAILY_CAP_USD = 50.0
EQUITY_FLOOR_USD = 200.0
MAX_POSITIONS = 1
SPREAD_MAX_PTS = 48               # normal ~38pts; was 60 — reject news/rollover spikes sooner
SL_MIN, SL_MAX = 4.0, 20.0        # SL floor ~10x spread; on a $2 stop the $0.38 toll is a 19% handicap
TP_MIN, TP_MAX = 2.0, 40.0
RR_MIN = 1.5                      # TP >= 1.5x SL: wider targets amortize the fixed spread toll
ROLLOVER_UTC_HOURS = (21, 22)     # NY close / daily rollover: thin book, wide spreads, bad fills
BASE_CONF = 60
# Tier-2 bucket gate — thresholds PRE-REGISTERED 2026-07-02, before live data existed:
# a (direction, session) bucket may only be judged at >=20 scored samples, and blocks
# below a 35% hit rate (P(<=6/20) ~= 5.8% for a fair coin — low false-block risk).
BUCKET_MIN_N = 20
BUCKET_MAX_HIT = 0.35
LOSS_STREAK_N = 3                 # user rule: 3 consecutive losses -> pause until next session


def loss_streak_paused(last_pnls, last_close_ts, now_ts, streak=LOSS_STREAK_N):
    """User rule (2026-07-02 strategy doc): after `streak` consecutive losing closes,
    no new trades until the NEXT 8h session block (boundaries 00/08/16 UTC) after the
    last loss. `last_pnls` is newest-first."""
    if len(last_pnls) < streak or any(p >= 0 for p in last_pnls[:streak]):
        return False
    sess = 8 * 3600
    next_session_start = (int(last_close_ts) // sess + 1) * sess
    return now_ts < next_session_start


def blocked_bucket(direction, session, bucket_stats):
    """Tier-2 deterministic learning gate: returns True when this (direction, session)
    bucket has proven itself bad per the pre-registered thresholds above.
    `bucket_stats`: {(direction, session): (hits, n)} from kb.bucket_hit_rates."""
    hits, n = bucket_stats.get((direction, session), (0, 0))
    return n >= BUCKET_MIN_N and (hits / n) < BUCKET_MAX_HIT


def check_gates(*, kill_flag, equity, realized_today, floating, open_positions,
                spread_pts, call, conf_min, hour_utc, bad_bucket=None,
                loss_streak=False, low_vol=False):
    """Ordered gates (spec §4 + Tier-1 cost hygiene + Tier-2 bucket + user risk rules).
    Returns (ok, reason). `call` is the predictor dict or None; `hour_utc` is the decision
    hour (0-23); `bad_bucket` is None or a label like "London:BUY"; `loss_streak` from
    loss_streak_paused(); `low_vol` when ATR14 is not above its 20-bar mean."""
    if kill_flag:
        return False, "kill_flag"
    if equity < EQUITY_FLOOR_USD:
        return False, "equity_floor"
    if realized_today + floating <= -DAILY_CAP_USD:
        return False, "daily_cap"
    if loss_streak:
        return False, "loss_streak"
    if open_positions >= MAX_POSITIONS:
        return False, "max_positions"
    if hour_utc in ROLLOVER_UTC_HOURS:
        return False, "rollover"
    if low_vol:
        return False, "low_vol"
    if spread_pts > SPREAD_MAX_PTS:
        return False, "spread"
    if not call or call.get("direction") not in ("BUY", "SELL"):
        return False, "no_call"
    if call["conf"] < conf_min:
        return False, f"conf<{conf_min}"
    if bad_bucket:
        return False, f"bucket:{bad_bucket}"
    if not (SL_MIN <= call["sl_usd"] <= SL_MAX):
        return False, "sl_bounds"
    if not (TP_MIN <= call["tp_usd"] <= TP_MAX):
        return False, "tp_bounds"
    if call["tp_usd"] < RR_MIN * call["sl_usd"]:
        return False, f"rr<{RR_MIN}"
    return True, "ok"


def dynamic_conf_min(hit_rate, prev=BASE_CONF):
    """Self-throttle (spec §4): rolling last-20 scored hit-rate -> required confidence.
    None (insufficient scored sample) -> BASE_CONF. 0.45-0.50 is a hysteresis band that
    holds the previous threshold so the gate doesn't flap around 45%."""
    if hit_rate is None:
        return BASE_CONF
    if hit_rate < 0.40:
        return 75
    if hit_rate < 0.45:
        return 70
    if hit_rate >= 0.50:
        return BASE_CONF
    return prev


if __name__ == "__main__":  # runnable self-check
    ok, r = check_gates(kill_flag=False, equity=390, realized_today=0, floating=0,
                        open_positions=0, spread_pts=38,
                        call={"direction": "BUY", "conf": 65, "sl_usd": 5, "tp_usd": 10},
                        conf_min=60, hour_utc=10)
    assert (ok, r) == (True, "ok"), (ok, r)
    assert check_gates(kill_flag=True, equity=390, realized_today=0, floating=0,
                       open_positions=0, spread_pts=38, call=None, conf_min=60,
                       hour_utc=10)[1] == "kill_flag"
    assert check_gates(kill_flag=False, equity=390, realized_today=0, floating=0,
                       open_positions=0, spread_pts=38, call=None, conf_min=60,
                       hour_utc=21)[1] == "rollover"
    assert dynamic_conf_min(0.39) == 75 and dynamic_conf_min(None) == 60
    print("risk self-check OK")
