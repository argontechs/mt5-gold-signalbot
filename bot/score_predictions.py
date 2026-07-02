"""Offline direction-accuracy scorer for the READ-ONLY signal bot (§6.1 / §8).

Resolves the review-#2 MED "scorer cannot compute accuracy from DB": every prediction now
persists an ABSOLUTE reference price + timestamp (journal.log_prediction ref_price/ref_ts),
so this script can join each logged directional call to the *subsequently realized H1 move*
and report how often the model's BUY/SELL guess pointed the right way.

  prediction (ref_ts, ref_price, direction)  →  close of the H1 bar `horizon_bars` after ref_ts
  hit  ⟺  (move up and BUY) or (move down and SELL)     [a flat move counts as a miss]

The report shows overall n / hit% and the by-conviction buckets 60-69 / 70-79 / 80+, with a
loud small-sample disclaimer: this is NOT an edge, is NOT net of cost, and prior testing put
the engine at ~52.8% direction (a coin-flip). Any number here is noise until n is large.

Honesty invariant: predictions whose ref_price/ref_ts were never stored (older rows), and
predictions with no forward bar to score against, are NOT silently dropped into the hit-rate —
they are counted separately (`no_ref` / `unscored`) so the denominator can never be flattered.

Standard library only. MetaTrader5 is imported LAZILY inside main() (VPS `--source mt5` path)
so this module imports cleanly on a machine with no MT5/pandas — the dry run uses a saved bar
fixture file (`--bars forward_h1_bars.json`) instead.

Run (dry, from a fixture):  python3 bot/score_predictions.py --db signals.db --bars bars.json
Run (self-check):           python3 bot/score_predictions.py --selftest
"""
import bisect
import json
import os
import sys

if __name__ == "__main__" and __package__ in (None, ""):
    # allow `python3 bot/score_predictions.py` to resolve the `bot` package
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot import journal  # stdlib sqlite only — no pandas / MT5 pulled in here

_BUCKETS = ("60-69", "70-79", "80+")


def _bucket(conf):
    """Confidence bucket (§5.6), or None below the fire threshold (conf < 60 / missing)."""
    if conf is None or conf < 60:
        return None
    if conf < 70:
        return "60-69"
    if conf < 80:
        return "70-79"
    return "80+"


def _bar_ts(bar):
    """Bar open-time from a fixture dict / tuple. Accepts 'ts' or MT5-style 'time'."""
    if isinstance(bar, dict):
        return float(bar["ts"] if "ts" in bar else bar["time"])
    return float(bar[0])


def _bar_close(bar):
    if isinstance(bar, dict):
        return float(bar["close"])
    return float(bar[1])


def _forward_close(ref_ts, bars_ts, bars_close, horizon_bars):
    """Close of the bar `horizon_bars` after ref_ts, or None if the tape doesn't reach that far.

    `bisect_right` finds the first bar that OPENED strictly after the prediction (so the bar
    already forming at ref_ts — whose close was unknown when the call was made — is skipped),
    then we step forward horizon_bars-1 more bars. Insufficient forward data ⇒ None (unscored).
    """
    j = bisect.bisect_right(bars_ts, ref_ts)
    idx = j + horizon_bars - 1
    if idx < 0 or idx >= len(bars_close):
        return None
    return bars_close[idx]


def score_predictions(predictions, bars, horizon_bars=1):
    """Pure core: score directional predictions against realized forward H1 closes.

        predictions : iterable of dicts with keys direction, conf, ref_price, ref_ts
        bars        : iterable of forward H1 bars ({'ts'/'time', 'close'} or (ts, close) tuples)
        horizon_bars: how many H1 bars ahead the realized move is measured to (default 1)

    Returns a report dict (see module docstring). Non-directional calls (FLAT / None), rows
    with no stored reference, and rows with no forward bar are excluded from n/hit% and counted
    separately so the hit-rate denominator is honest.
    """
    norm = sorted((_bar_ts(b), _bar_close(b)) for b in bars)
    bars_ts = [t for t, _ in norm]
    bars_close = [c for _, c in norm]

    buckets = {k: [0, 0] for k in _BUCKETS}   # bucket -> [n, hits]
    n = hits = unscored = no_ref = flat = 0
    for p in predictions:
        direction = p.get("direction")
        if direction not in ("BUY", "SELL"):
            flat += 1                          # no directional claim to score
            continue
        ref_ts, ref_price = p.get("ref_ts"), p.get("ref_price")
        if ref_ts is None or ref_price is None:
            no_ref += 1                        # older row: never stored a reference (review-#2)
            continue
        fwd = _forward_close(ref_ts, bars_ts, bars_close, horizon_bars)
        if fwd is None:
            unscored += 1                      # not enough forward tape yet
            continue
        move = fwd - ref_price
        hit = (move > 0 and direction == "BUY") or (move < 0 and direction == "SELL")
        n += 1
        hits += 1 if hit else 0
        b = _bucket(p.get("conf"))
        if b is not None:
            buckets[b][0] += 1
            buckets[b][1] += 1 if hit else 0

    by_conf = {
        k: {"n": bn, "hits": bh, "hit_pct": round(bh / bn * 100, 1) if bn else None}
        for k, (bn, bh) in buckets.items()
    }
    return {
        "n": n,
        "hits": hits,
        "hit_pct": round(hits / n * 100, 1) if n else None,
        "unscored": unscored,
        "no_ref": no_ref,
        "flat_preds": flat,
        "by_conf": by_conf,
        "horizon_bars": horizon_bars,
    }


def load_predictions(con):
    """All predictions ordered by their reference time (falling back to log time)."""
    rows = con.execute(
        "SELECT direction, conf, ref_price, ref_ts FROM predictions "
        "ORDER BY COALESCE(ref_ts, ts)").fetchall()
    return [{"direction": d, "conf": c, "ref_price": rp, "ref_ts": rt}
            for (d, c, rp, rt) in rows]


def load_bars_fixture(path):
    """Forward H1 bars from a saved JSON fixture (dry run / VPS-free)."""
    with open(path) as f:
        data = json.load(f)
    return data["bars"] if isinstance(data, dict) and "bars" in data else data


def load_bars_mt5(symbol, count):
    """VPS-only: pull `count` recent H1 bars from MT5 history. Imported LAZILY so this module
    stays free of MetaTrader5 at import time (dry-run machines have no MT5)."""
    import MetaTrader5 as mt5  # noqa: E402  (lazy — VPS path only)
    if not mt5.initialize():
        raise RuntimeError(f"mt5.initialize failed: {mt5.last_error()}")
    try:
        rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_H1, 0, count)
    finally:
        mt5.shutdown()
    if rates is None:
        raise RuntimeError(f"no H1 rates for {symbol}: {mt5.last_error()}")
    return [{"ts": float(r["time"]), "close": float(r["close"])} for r in rates]


def format_report(report):
    r = report
    lines = []
    lines.append("─ DIRECTION-ACCURACY REPORT (offline · small-sample estimate) ─")
    hp = "n/a" if r["hit_pct"] is None else f"{r['hit_pct']:.1f}%"
    lines.append(f"scored {r['n']} directional calls · hit-rate {hp} "
                 f"(realized {r['horizon_bars']}×H1 close vs ref price)")
    lines.append("by model conviction (self-rated, uncalibrated — NOT a win probability):")
    for k in _BUCKETS:
        b = r["by_conf"][k]
        bhp = "n/a" if b["hit_pct"] is None else f"{b['hit_pct']:.1f}%"
        lines.append(f"  {k:>6}: {bhp:>6}  (n={b['n']})")
    lines.append(f"excluded: {r['flat_preds']} flat/no-direction · "
                 f"{r['no_ref']} without a stored reference · "
                 f"{r['unscored']} without enough forward tape")
    lines.append("⚠ SMALL-SAMPLE ESTIMATE — not an edge, not net of cost. This only checks "
                 "whether the")
    lines.append("  directional guess matched the next-H1 close. Prior testing put this engine "
                 "at ~52.8%")
    lines.append("  direction (a coin-flip); treat any number above as noise until n is large.")
    return "\n".join(lines)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Offline direction-accuracy scorer (§8).")
    ap.add_argument("--db", default=journal.DEFAULT_DB, help="predictions DB (default: journal DB)")
    ap.add_argument("--bars", help="forward H1 bars JSON fixture (dry run)")
    ap.add_argument("--source", choices=("fixture", "mt5"), default="fixture",
                    help="where forward bars come from (default: fixture)")
    ap.add_argument("--symbol", default="XAUUSD.stp", help="symbol for --source mt5")
    ap.add_argument("--mt5-count", type=int, default=5000, help="H1 bars to pull for --source mt5")
    ap.add_argument("--horizon", type=int, default=1, help="H1 bars ahead to score against (default 1)")
    ap.add_argument("--selftest", action="store_true", help="run the built-in assertions and exit")
    args = ap.parse_args(argv)

    if args.selftest:
        _selftest()
        print("score_predictions self-check OK")
        return 0

    if args.source == "mt5":
        bars = load_bars_mt5(args.symbol, args.mt5_count)
    else:
        if not args.bars:
            ap.error("--bars is required for --source fixture (or pass --source mt5 on the VPS)")
        bars = load_bars_fixture(args.bars)

    con = journal.connect(args.db)
    try:
        report = score_predictions(load_predictions(con), bars, horizon_bars=args.horizon)
    finally:
        con.close()
    print(format_report(report))
    return 0


def _selftest():
    """Tiny inline assertion so `--selftest` proves the pure core without a DB or fixture file."""
    bars = [(0, 100.0), (3600, 102.0), (7200, 99.0)]
    preds = [
        {"direction": "BUY", "conf": 72, "ref_price": 100.0, "ref_ts": 100},   # -> 102 up  hit
        {"direction": "SELL", "conf": 85, "ref_price": 102.0, "ref_ts": 3700}, # -> 99 down hit
        {"direction": "BUY", "conf": 65, "ref_price": 102.0, "ref_ts": 3800},  # -> 99 down miss
        {"direction": "FLAT", "conf": 50, "ref_price": 100.0, "ref_ts": 100},  # excluded (flat)
        {"direction": "BUY", "conf": 70, "ref_price": 99.0, "ref_ts": 9999},   # excluded (no fwd)
        {"direction": "SELL", "conf": 90, "ref_price": 1.0, "ref_ts": None},   # excluded (no ref)
    ]
    r = score_predictions(preds, bars)
    assert r["n"] == 3 and r["hits"] == 2 and r["hit_pct"] == 66.7, r
    assert r["flat_preds"] == 1 and r["unscored"] == 1 and r["no_ref"] == 1, r
    assert r["by_conf"]["80+"] == {"n": 1, "hits": 1, "hit_pct": 100.0}, r["by_conf"]
    assert r["by_conf"]["60-69"] == {"n": 1, "hits": 0, "hit_pct": 0.0}, r["by_conf"]


if __name__ == "__main__":
    raise SystemExit(main())
