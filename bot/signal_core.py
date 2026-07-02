"""Pure, dependency-free core logic for the READ-ONLY signal bot.

Standard-library only — this module imports **nothing** (no MetaTrader5, no pandas,
no bot.pusher / bot.snapshot / bot.executor). Every function here is a pure,
side-effect-free transformation of its arguments, so it is trivially unit-testable
without a broker connection, without the network, and without a wall clock.

The signal bot's stateful loop (bot/signalbot.py) calls these to make the honest,
no-implied-edge decisions the spec requires:

  * resolution()  — §4.2 / §5.5  did the polled bar High/Low hit SL or TP?
                    Both-in-one-window ambiguity is broken PESSIMISTICALLY (SL first).
  * is_fresh()    — §4.4 / §4.7  ATR-keyed dedup: a same-direction setup within k*ATR
                    of the last fired one is NOT fresh.
  * market_open() — §4.6         liveness by broker tick.time ADVANCING (offset-agnostic),
                    with an N-consecutive-stale debounce. State is passed IN and OUT
                    (the caller supplies tick_time; the clock is never read here), so it
                    is deterministic and safe to call more than once per cycle.
  * net_r()       — §5.4 / §5.5  R multiple NET of an estimated round-trip cost
                    (spread + commission), with a direction-correct gross move.

Honesty invariant: none of these imply an edge. They only score what actually happened,
net of cost, as pessimistically as the read-only (no broker SL/TP order) design allows.
"""

# --- defaults mirrored from the spec (callers may override per-call) ---
STALE_POLLS = 3        # §4.6 consecutive non-advancing reads before "market closed"
FRESH_ATR_FRAC = 0.5   # §4.7 same-direction entry must move > k*ATR to count as fresh


def resolution(direction, sl, tp, high_since, low_since):
    """Did price hit SL or TP, given the max-High / min-Low since the last poll?

    Read-only ⇒ there is no broker SL/TP order; hit/miss is *inferred* from the bar
    extremes the caller has seen since the previous poll (max-High / min-Low over every
    bar since last_proc_bar plus the live forming extremes, §4.5).

    Pessimistic tie-break: if BOTH barriers fall inside the same window we cannot know the
    order-of-touch, so we resolve the LOSS ('SL' is checked FIRST) — matching the repo's
    triple-barrier convention and never flattering the book.

        direction : 'BUY' | 'SELL'
        sl, tp    : absolute SL / TP prices (from bot.pricing.sl_tp_prices)
        high_since: highest High seen since the last poll
        low_since : lowest  Low  seen since the last poll

    Returns 'SL' | 'TP' | None  (None ⇒ neither barrier touched → stay ACTIVE).
    Horizon/expiry is handled by the caller, not here.
    """
    if direction == "BUY":
        # SL is below entry, TP is above entry.
        if low_since <= sl:      # checked FIRST → pessimistic
            return "SL"
        if high_since >= tp:
            return "TP"
    else:  # SELL — SL is above entry, TP is below entry.
        if high_since >= sl:     # checked FIRST → pessimistic
            return "SL"
        if low_since <= tp:
            return "TP"
    return None


def is_fresh(new_dir, new_entry, last_signal, atr, k=FRESH_ATR_FRAC):
    """ATR-keyed dedup (§4.7). A same-direction setup within k*ATR of the last one is stale.

        new_dir    : 'BUY' | 'SELL' of the candidate setup
        new_entry  : candidate entry price (~current forming-bar Close)
        last_signal: dict of the last fired setup with 'dir' (or 'direction') and 'entry',
                     or None if nothing has fired yet
        atr        : current ATR — a STABLE per-look reference (NOT the per-call sl_usd,
                     which changes every call and would make the same level look "fresh")
        k          : ATR fraction threshold (default FRESH_ATR_FRAC = 0.5)

    Fresh iff there is no prior signal, OR the direction flipped, OR the entry moved MORE
    than k*ATR from the last entry (strict >, so a move of exactly k*ATR is NOT fresh).
    """
    if last_signal is None:
        return True
    last_dir = last_signal.get("dir", last_signal.get("direction"))
    if new_dir != last_dir:
        return True
    return abs(new_entry - last_signal["entry"]) > k * atr


def market_open(tick_time, tick_hist, stale_polls=STALE_POLLS):
    """Feed liveness by broker tick.time ADVANCING — pure, offset-agnostic, debounced (§4.6).

    The clock is NEVER read here: the caller supplies the current broker tick.time (server
    time, unknown offset) and the prior history; this function returns the verdict AND the
    updated history. Because state goes in and out (nothing global is mutated), it is
    deterministic and safe to call more than once per cycle — the caller decides what to
    persist.

        tick_time : current broker tick.time (int/float epoch, server tz), or None / 0
                    when there was no tick this poll
        tick_hist : list of prior readings (each int/float or None). NOT mutated.
        stale_polls: debounce depth N (default STALE_POLLS = 3)

    Returns (is_open, new_tick_hist).

    OPEN iff tick.time advanced across ANY consecutive pair within the last stale_polls+1
    readings. A single transient stale / None read therefore does NOT flip to closed while
    an earlier advance is still inside the window; it takes stale_polls consecutive
    non-advancing reads to push every advance out of the window and commit to CLOSED.
    With fewer than two valid readings there is not enough history, so we assume OPEN and
    re-confirm on the next poll (matches the spec's "assume open, re-confirm").
    """
    new_hist = list(tick_hist)                 # never mutate the caller's list
    new_hist.append(tick_time)
    new_hist = new_hist[-(stale_polls + 1):]   # keep only the debounce window
    times = [t for t in new_hist if t is not None and t != 0]
    if len(times) < 2:
        return True, new_hist                  # insufficient history → assume open
    advanced = any(times[i] > times[i - 1] for i in range(1, len(times)))
    return advanced, new_hist


def net_r(direction, entry, exit_px, sl_usd, tp_usd, spread_usd, commission_usd):
    """R multiple NET of an estimated round-trip cost (§5.4 / §5.5). Pure — no MT5.

        direction     : 'BUY' | 'SELL'
        entry         : entry price (build_snapshot Close ≈ bid/mid at fire)
        exit_px       : resolved exit price (SL / TP / horizon last price)
        sl_usd        : risk distance in $ (R denominator; must be > 0)
        tp_usd        : reward distance in $ — accepted for interface completeness;
                        the realized R is derived from the ACTUAL exit_px, not tp_usd
        spread_usd    : current spread in $ (round-trip entry+exit modelled below)
        commission_usd: round-trip commission in $

    gross_move = (exit-entry) for BUY else (entry-exit)  — direction-correct
    cost_usd   = spread_usd + commission_usd             — entry+exit modelled as one cost
    r_mult     = (gross_move - cost_usd) / sl_usd

    So a clean WIN at TP ≈ (tp_usd - cost)/sl_usd and a clean LOSS at SL ≈ -(sl_usd + cost)/sl_usd:
    cost always drags R toward loss, on exactly the spread axis that flips gold negative.
    """
    if sl_usd <= 0:
        raise ValueError("sl_usd must be > 0 to compute an R multiple")
    cost = abs(spread_usd) + abs(commission_usd)          # round-trip, always a drag
    gross = (exit_px - entry) if direction == "BUY" else (entry - exit_px)
    return (gross - cost) / sl_usd


if __name__ == "__main__":
    # --------------------------------------------------------------------- #
    # Pure self-tests — stdlib only, no MT5 / pandas / network / wall clock. #
    # Run: python3 bot/signal_core.py                                        #
    # --------------------------------------------------------------------- #

    # ---- resolution() : BUY / SELL / no-hit / both-hit pessimistic --------
    # BUY: sl below (3985), tp above (4030)
    assert resolution("BUY", 3985, 4030, high_since=4020, low_since=3990) is None   # neither
    assert resolution("BUY", 3985, 4030, high_since=4035, low_since=3995) == "TP"   # tp only
    assert resolution("BUY", 3985, 4030, high_since=4020, low_since=3980) == "SL"   # sl only
    assert resolution("BUY", 3985, 4030, high_since=4035, low_since=3980) == "SL"   # BOTH → pessimistic SL
    assert resolution("BUY", 3985, 4030, high_since=4029, low_since=3985) == "SL"   # low == sl (<=)
    assert resolution("BUY", 3985, 4030, high_since=4030, low_since=3986) == "TP"   # high == tp (>=)
    # SELL: sl above (4120), tp below (4060)
    assert resolution("SELL", 4120, 4060, high_since=4110, low_since=4070) is None  # neither
    assert resolution("SELL", 4120, 4060, high_since=4110, low_since=4055) == "TP"  # tp only
    assert resolution("SELL", 4120, 4060, high_since=4125, low_since=4090) == "SL"  # sl only
    assert resolution("SELL", 4120, 4060, high_since=4125, low_since=4055) == "SL"  # BOTH → pessimistic SL
    assert resolution("SELL", 4120, 4060, high_since=4120, low_since=4090) == "SL"  # high == sl (>=)
    assert resolution("SELL", 4120, 4060, high_since=4110, low_since=4060) == "TP"  # low == tp (<=)

    # ---- is_fresh() : first / flip / within-vs-beyond k*ATR ---------------
    ATR = 10.0
    assert is_fresh("BUY", 4000.0, None, ATR) is True                               # nothing fired yet
    last = {"dir": "BUY", "entry": 4000.0}
    assert is_fresh("SELL", 4000.0, last, ATR) is True                              # opposite dir → fresh
    # same dir, within k*ATR (k=0.5 → threshold 5.0)
    assert is_fresh("BUY", 4003.0, last, ATR) is False                              # |3| <= 5 → NOT fresh
    assert is_fresh("BUY", 4005.0, last, ATR) is False                              # |5| == 5 → NOT fresh (strict >)
    # same dir, beyond k*ATR
    assert is_fresh("BUY", 4006.0, last, ATR) is True                               # |6| > 5 → fresh
    assert is_fresh("BUY", 3990.0, last, ATR) is True                               # |10| > 5 → fresh (below too)
    # 'direction' key accepted as an alias for 'dir'
    assert is_fresh("BUY", 4003.0, {"direction": "BUY", "entry": 4000.0}, ATR) is False
    # explicit k override
    assert is_fresh("BUY", 4006.0, last, ATR, k=1.0) is False                       # |6| <= 10 → NOT fresh

    # ---- market_open() : advancing vs N-consecutive-stale debounce --------
    # Advancing feed → open on every read that has enough history.
    ok, h = market_open(100, [], stale_polls=3);  assert ok is True and h == [100]  # insufficient hist → assume open
    ok, h = market_open(101, h, stale_polls=3);   assert ok is True                 # advanced
    ok, h = market_open(102, h, stale_polls=3);   assert ok is True and h == [100, 101, 102]
    # Now the feed STICKS at 102. Debounce holds until N consecutive stale reads.
    ok, h = market_open(102, h, stale_polls=3);   assert ok is True                 # 1 stale, advance still in window
    ok, h = market_open(102, h, stale_polls=3);   assert ok is True                 # 2 stale, still open
    ok, h = market_open(102, h, stale_polls=3);   assert ok is False and h == [102, 102, 102, 102]  # 3 stale → CLOSED
    # A single transient None does NOT flip a healthy advancing feed to closed.
    ok, h = market_open(200, [], stale_polls=3)
    ok, h = market_open(201, h, stale_polls=3);   assert ok is True                 # advanced
    ok, h = market_open(None, h, stale_polls=3);  assert ok is True                 # transient gap ignored
    ok, h = market_open(0, h, stale_polls=3);     assert ok is True                 # tick.time==0 also ignored
    # Purity: calling again with the SAME inputs yields the SAME result and never mutates
    # the caller's list (no hidden global state that breaks on a second call per cycle).
    base = [300, 301]
    r1, o1 = market_open(302, base, stale_polls=3)
    r2, o2 = market_open(302, base, stale_polls=3)
    assert r1 == r2 and o1 == o2 and base == [300, 301]                             # input untouched

    # ---- net_r() : WIN / LOSS math, direction correctness, cost drag ------
    SL, TP, SPR, COM = 15.0, 40.0, 0.5, 0.7
    COST = SPR + COM                                                                # 1.2
    # BUY WIN at TP ≈ (tp_usd - cost)/sl_usd
    assert abs(net_r("BUY", 4000, 4040, SL, TP, SPR, COM) - (TP - COST) / SL) < 1e-9
    # BUY LOSS at SL ≈ -(sl_usd + cost)/sl_usd
    assert abs(net_r("BUY", 4000, 3985, SL, TP, SPR, COM) - (-(SL + COST)) / SL) < 1e-9
    # SELL WIN at TP (price fell 40)
    assert abs(net_r("SELL", 4100, 4060, SL, TP, SPR, COM) - (TP - COST) / SL) < 1e-9
    # SELL LOSS at SL (price rose 15)
    assert abs(net_r("SELL", 4100, 4115, SL, TP, SPR, COM) - (-(SL + COST)) / SL) < 1e-9
    # Direction correctness: same entry & exit, opposite side → opposite-sign gross.
    rb = net_r("BUY", 4000, 4040, SL, TP, 0, 0)
    rs = net_r("SELL", 4000, 4040, SL, TP, 0, 0)
    assert rb > 0 and rs < 0 and abs(rb + rs) < 1e-9
    # Cost strictly reduces R on a win, and makes a loss strictly more negative.
    assert net_r("BUY", 4000, 4040, SL, TP, SPR, COM) < net_r("BUY", 4000, 4040, SL, TP, 0, 0)
    assert net_r("BUY", 4000, 3985, SL, TP, SPR, COM) < net_r("BUY", 4000, 3985, SL, TP, 0, 0)
    # A clean SL loss with zero modelled cost is exactly -1R (sanity of the R denominator).
    assert abs(net_r("BUY", 4000, 3985, SL, TP, 0, 0) - (-1.0)) < 1e-9
    # sl_usd must be positive.
    try:
        net_r("BUY", 4000, 4040, 0, TP, SPR, COM)
        raise AssertionError("expected ValueError for sl_usd == 0")
    except ValueError:
        pass

    print("signal_core self-tests OK "
          "(resolution · is_fresh · market_open · net_r)")
