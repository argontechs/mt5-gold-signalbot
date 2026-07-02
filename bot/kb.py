"""Learning knowledge base (spec §5). SQLite + stdlib only — NO MetaTrader5 import.

The KB provably changes behavior from experience in exactly three sanctioned ways:
1. retrieval of similar past setups + honest aggregates INTO the LLM prompt (advisory),
2. versioned LLM-distilled lessons INTO the prompt (advisory),
3. the rolling scored hit-rate that drives risk.dynamic_conf_min (deterministic).
Nothing here mutates gate constants.
"""
import time
from datetime import datetime, timezone

from bot.score_predictions import score_predictions

FEATURE_KEYS = ("rsi", "adx", "atr", "ema_spread", "hour_utc", "dow", "spread_pts", "price")


def features_from(df, spread_pts, now_ts):
    """Numeric decision-time context from the LAST row of a mt5read.recent_df frame."""
    r = df.iloc[-1]
    dt = datetime.fromtimestamp(float(now_ts), tz=timezone.utc)
    return {
        "rsi": float(r["rsi"]), "adx": float(r["adx"]), "atr": float(r["atr"]),
        "ema_spread": float(r["ema_fast"] - r["ema_slow"]),
        "hour_utc": dt.hour, "dow": dt.weekday(),
        "spread_pts": float(spread_pts), "price": float(r["Close"]),
    }


def capture(con, pred_id, feats, kb_block="", ts=None):
    cur = con.execute(
        "INSERT INTO decision_context(pred_id,ts,rsi,adx,atr,ema_spread,hour_utc,dow,"
        "spread_pts,price,kb_block) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (pred_id, ts or time.time(), feats["rsi"], feats["adx"], feats["atr"],
         feats["ema_spread"], feats["hour_utc"], feats["dow"], feats["spread_pts"],
         feats["price"], kb_block))
    con.commit()
    return cur.lastrowid


def grade_r(pnl, sl_usd, lots):
    """R-multiple: realized pnl over planned risk. 1 lot gold = 100 oz -> $100 per $1 move."""
    risk_usd = (sl_usd or 0) * 100 * (lots or 0)
    return round(pnl / risk_usd, 2) if risk_usd else None


def scored_rows(con, bars, limit=200):
    """Row-level honest scoring (newest first): one dict per prediction that is scoreable
    against `bars` (same join semantics as score_predictions, applied per row)."""
    rows = con.execute(
        "SELECT ts, direction, conf, ref_price, ref_ts FROM predictions "
        "ORDER BY COALESCE(ref_ts, ts) DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for ts, direction, conf, ref_price, ref_ts in rows:
        rep = score_predictions(
            [{"direction": direction, "conf": conf, "ref_price": ref_price,
              "ref_ts": ref_ts}], bars, horizon_bars=1)
        if rep["n"] == 1:
            dt = datetime.fromtimestamp(float(ref_ts), tz=timezone.utc)
            out.append({"ts": ref_ts, "direction": direction, "conf": conf,
                        "hour_utc": dt.hour, "hit": rep["hits"] == 1})
    return out


def recent_hit_rate(con, bars, n=20):
    """Hit fraction over the newest n scored predictions; None below the sample floor
    (drives risk.dynamic_conf_min — None deliberately maps to the BASE threshold)."""
    rows = scored_rows(con, bars, limit=max(n * 3, 60))[:n]
    if len(rows) < n:
        return None
    return sum(1 for r in rows if r["hit"]) / n
