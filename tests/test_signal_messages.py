"""The HONESTY GATE (review-#2 HIGH #2, spec §5.6/§8).

The 'no implied edge' invariant is the crux of this whole tool, and it silently regresses the
moment a disclosure string is renamed, dropped, or moved off the new-signal message. The Phase-5
behavioural test (test_signal_loop.py) checks the STATE MACHINE; this file checks the OUTGOING
CONTENT of the two message builders, with a fixture signal_stats dict — so a message that fires
correctly but lies (or goes silent about the coin-flip reality) fails here.

Asserts, from a fixture stats dict:
  * build_signal_message CONTAINS 'Model conviction' + the exact '(self-rated, uncalibrated —
    NOT a win probability)' qualifier, and NO bare 'Confidence';
  * build_signal_message CONTAINS the no-edge line and the all-in expectancy + the W/L/E counts;
  * build_outcome_message CONTAINS the read-only inference disclaimer + the no-edge line.

Runs standalone (`python3 tests/test_signal_messages.py`) AND under pytest — no MT5, no network.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root
from bot import signalbot as sb  # noqa: E402


# A fixture scoreboard: 41 fired (18 WIN / 22 LOSS / 1 EXPIRED), net-negative all-in expectancy
# (a coin-flip book), enough resolved to show real rates, and a full confidence-bucket set.
STATS = {
    "fired": 41, "win": 18, "loss": 22, "expired": 1,
    "all_in_expectancy_r": -0.04, "win_rate_of_resolved": 45.0, "expired_r": -0.20,
    "by_conf": {"60-69": {"win_pct": 42.0, "n": 12},
                "70-79": {"win_pct": 44.0, "n": 18},
                "80+": {"win_pct": 47.0, "n": 11}},
    "enough": True,
}


def _signal_msg(direction="SELL", conf=72, entry=4100.0, sl_usd=15.0, tp_usd=40.0):
    p = dict(direction=direction, conf=conf, sl_usd=sl_usd, tp_usd=tp_usd,
             why="rejection at 4100 supply, H1 momentum rolling over")
    sl, tp = sb.sl_tp_prices(direction, entry, sl_usd, tp_usd)
    return sb.build_signal_message("XAUUSD.stp", p, entry, sl, tp, STATS)


def test_signal_message_conviction_relabel_and_no_bare_confidence():
    m = _signal_msg(conf=72)
    # Relabelled conviction present, with the exact uncalibrated qualifier.
    assert "Model conviction" in m, m
    assert "Model conviction: 72%" in m, m
    assert sb.CONVICTION_QUALIFIER in m, m
    assert "(self-rated, uncalibrated — NOT a win probability)" in m, m
    # NEVER a bare 'Confidence' anywhere in the message (BLOCKER-fix).
    assert "Confidence" not in m, m


def test_signal_message_scoreboard_all_in_expectancy_and_wle_counts():
    m = _signal_msg()
    # All-in expectancy (PRIMARY, over WIN+LOSS+EXPIRED) surfaced on the NEW-signal message...
    assert "all-in expectancy" in m, m
    assert "all-in expectancy -0.04R" in m, m
    # ...beside one consistent W/L/E count set.
    assert "W/L/E 18/22/1" in m, m
    assert "41 fired" in m, m
    # Confidence-bucketed hit-rate present (higher self-rating is visibly not a higher hit-rate).
    assert "by conviction" in m and "60-69" in m, m


def test_signal_message_no_edge_footer_present():
    m = _signal_msg()
    assert sb.NO_EDGE_LINE in m, m
    assert "no edge is proven" in m, m
    assert "52.8% direction" in m, m


def test_signal_message_carries_entry_sl_tp_and_rr():
    m = _signal_msg(direction="SELL", entry=4100.0, sl_usd=15.0, tp_usd=40.0)
    assert "Entry 4100.00" in m, m
    assert "SL 4115.00" in m and "TP 4060.00" in m, m       # SELL: SL above, TP below
    assert "R:R 1:2.7" in m, m                              # 40/15 == 2.67 -> 2.7


def test_signal_message_scoreboard_na_below_min_sample():
    """Below the min resolved sample the PRIMARY + secondary rates read 'n/a' — a single-sample
    book can never render a headline number as if it were meaningful."""
    scant = {"fired": 2, "win": 1, "loss": 1, "expired": 0,
             "all_in_expectancy_r": None, "win_rate_of_resolved": None, "expired_r": None,
             "by_conf": {"60-69": {"win_pct": None, "n": 0},
                         "70-79": {"win_pct": None, "n": 0},
                         "80+": {"win_pct": None, "n": 0}},
             "enough": False}
    p = dict(direction="BUY", conf=64, sl_usd=8.0, tp_usd=16.0, why="reclaim")
    sl, tp = sb.sl_tp_prices("BUY", 4000.0, 8.0, 16.0)
    m = sb.build_signal_message("XAUUSD.stp", p, 4000.0, sl, tp, scant)
    assert "all-in expectancy n/a" in m, m
    assert "win n/a (of resolved)" in m, m
    assert sb.NO_EDGE_LINE in m and "Confidence" not in m, m


def test_outcome_message_readonly_disclaimer_and_no_edge():
    sig = dict(direction="SELL", entry=4100.0)
    o = sb.build_outcome_message("XAUUSD.stp", sig, "LOSS", 4115.0, -1.1, "sl", STATS,
                                 held_sec=3 * 3600 + 20 * 60)
    # Outcome header, net-of-cost R, hold time.
    assert "❌ LOSS" in o, o
    assert "-1.10R (net of est. costs)" in o, o
    assert "Held 3h20m" in o, o
    # The read-only approximation disclaimer (outcome inferred from polled price).
    assert sb.READONLY_DISCLAIMER in o, o
    assert "outcome inferred from polled" in o, o
    # The no-edge footer travels on the outcome message too.
    assert sb.NO_EDGE_LINE in o, o
    assert "Confidence" not in o, o


def test_outcome_message_headers_map_tp_sl_expired():
    sig = dict(direction="BUY", entry=4000.0)
    win = sb.build_outcome_message("XAUUSD.stp", sig, "WIN", 4030.0, 1.9, "tp", STATS, held_sec=60)
    exp = sb.build_outcome_message("XAUUSD.stp", sig, "EXPIRED", 4005.0, 0.1, "horizon", STATS,
                                   held_sec=86400)
    assert "✅ WIN" in win and "tp" in win, win
    assert "⌛ EXPIRED" in exp, exp
    assert sb.NO_EDGE_LINE in win and sb.NO_EDGE_LINE in exp, (win, exp)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"OK  {fn.__name__}")
    print(f"\nall {len(fns)} honesty-gate assertions passed")
