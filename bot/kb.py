"""Learning knowledge base (spec §5). SQLite + stdlib only — NO MetaTrader5 import.

The KB provably changes behavior from experience in exactly three sanctioned ways:
1. retrieval of similar past setups + honest aggregates INTO the LLM prompt (advisory),
2. versioned LLM-distilled lessons INTO the prompt (advisory),
3. the rolling scored hit-rate that drives risk.dynamic_conf_min (deterministic).
Nothing here mutates gate constants.
"""
import math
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
        "WHERE direction IN ('BUY','SELL') "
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


SESSIONS = ((0, 8, "Asia"), (8, 16, "London"), (16, 24, "NY"))
_SIM_KEYS = ("rsi", "adx", "atr", "ema_spread", "spread_pts")  # + hour sin/cos below


def _session(hour_utc):
    for lo, hi, name in SESSIONS:
        if lo <= hour_utc < hi:
            return name
    return "?"


session_name = _session  # public alias — live_run uses it for the Tier-2 bucket gate


def bucket_hit_rates(con, bars, limit=200):
    """Scored history bucketed by (direction, session) -> (hits, n).
    Feeds risk.blocked_bucket (Tier-2 deterministic gate). Demo history counts —
    same predictor, and the pre-registered n>=20 floor guards against noise."""
    out = {}
    for r in scored_rows(con, bars, limit=limit):
        k = (r["direction"], _session(r["hour_utc"]))
        h, n = out.get(k, (0, 0))
        out[k] = (h + (1 if r["hit"] else 0), n + 1)
    return out


def _vec(feats):
    h = 2 * math.pi * feats["hour_utc"] / 24.0
    return [float(feats[k]) for k in _SIM_KEYS] + [math.sin(h), math.cos(h)]


def similar_setups(con, feats, k=5):
    """Nearest k past decisions by z-normalized Euclidean distance, with graded outcomes.
    Plain Python over SQLite rows — at this scale (<=1000s of rows) k-NN needs no index."""
    rows = con.execute(
        "SELECT dc.ts, dc.rsi, dc.adx, dc.atr, dc.ema_spread, dc.hour_utc, dc.spread_pts,"
        " p.direction, p.conf, p.sl_usd, t.pnl, t.lots, t.account_login, t.status"
        " FROM decision_context dc JOIN predictions p ON p.id = dc.pred_id"
        " LEFT JOIN trades t ON t.pred_id = dc.pred_id"
        " WHERE p.direction IN ('BUY','SELL')").fetchall()
    if not rows:
        return []
    cands = []
    for (ts, rsi, adx, atr, es, hour, spr, direction, conf, sl_usd,
         pnl, lots, acct, status) in rows:
        f = {"rsi": rsi, "adx": adx, "atr": atr, "ema_spread": es, "hour_utc": hour or 0,
             "spread_pts": spr}
        cands.append((_vec(f), ts, direction, conf, sl_usd, pnl, lots, acct, status))
    dims = len(cands[0][0])
    mean = [sum(c[0][d] for c in cands) / len(cands) for d in range(dims)]
    sd = [max((sum((c[0][d] - mean[d]) ** 2 for c in cands) / len(cands)) ** 0.5, 1e-9)
          for d in range(dims)]
    q = _vec(feats)

    def dist(v):
        return sum(((v[d] - q[d]) / sd[d]) ** 2 for d in range(dims))

    cands.sort(key=lambda c: dist(c[0]))
    lines = []
    for _, ts, direction, conf, sl_usd, pnl, lots, acct, status in cands[:k]:
        when = datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
        if pnl is not None and status == "closed":
            r = grade_r(pnl, sl_usd, lots)
            outcome = f"{r:+.1f}R" if r is not None else f"pnl {pnl:+.2f}"
            tag = "[live]" if acct == 30157 else "[demo]"
        else:
            outcome, tag = "no trade (skipped/gated)", ""
        lines.append(f"- {when} {direction} conf{conf:.0f} -> {outcome} {tag}".rstrip())
    return lines


def aggregates(con, bars):
    """Honest rolling self-stats shown to the LLM (spec §5). Never implies edge."""
    rows = scored_rows(con, bars, limit=200)
    lines = []
    last = rows[:20]
    if last:
        hits = sum(1 for r in last if r["hit"])
        lines.append(f"- last {len(last)} directional calls: {hits}/{len(last)} correct "
                     f"({hits / len(last) * 100:.0f}%)")
    for direction in ("BUY", "SELL"):
        d = [r for r in rows if r["direction"] == direction]
        if d:
            lines.append(f"- {direction}: {sum(1 for r in d if r['hit'])}/{len(d)} correct")
    by_sess = {}
    for r in rows:
        by_sess.setdefault(_session(r["hour_utc"]), []).append(r["hit"])
    for name, hs in sorted(by_sess.items()):
        lines.append(f"- {name} session: {sum(hs)}/{len(hs)} correct")
    # Live: exact match to 30157. Demo: NULL or any non-30157 account.
    for label, where_clause in (("live", "t.account_login=30157"),
                                ("demo", "(t.account_login IS NULL OR t.account_login != 30157)")):
        result = con.execute(
            "SELECT COUNT(*), COALESCE(SUM(t.pnl),0), COALESCE(SUM(p.sl_usd * 100 * t.lots),NULL) "
            "FROM trades t JOIN predictions p ON t.pred_id = p.id "
            f"WHERE t.status='closed' AND {where_clause}").fetchone()
        if result[0]:
            count, total_pnl, total_risk = result
            if total_risk and total_risk > 0:
                avg_r = round(total_pnl / total_risk, 2)
                lines.append(f"- {label} closed trades: {count}, expectancy {avg_r:+.2f}R, pnl ${total_pnl:+.2f}")
            else:
                lines.append(f"- {label} closed trades: {count}, pnl ${total_pnl:+.2f}")
    return lines


# ---- lessons ------------------------------------------------------------------------------
DISTILL_PROMPT = (
    "You are reviewing your own gold-trading journal below. Each line is one past decision "
    "with its market context and graded outcome (R multiples; negative = loss; 'no trade' = "
    "skipped). Write AT MOST 10 short bullet lessons about WHEN your calls tend to win or "
    "lose (sessions, indicator ranges, directions, regimes). Be specific, cite counts from "
    "the data. Output only the bullets.\n\nJOURNAL:\n")


def latest_lessons(con):
    row = con.execute("SELECT text FROM lessons ORDER BY version DESC LIMIT 1").fetchone()
    return row[0] if row else None


def add_lessons(con, text, n_closed, ts=None):
    v = (con.execute("SELECT COALESCE(MAX(version),0) FROM lessons").fetchone()[0] or 0) + 1
    con.execute("INSERT INTO lessons(ts,version,text,n_closed_at) VALUES(?,?,?,?)",
                (ts or time.time(), v, text, n_closed))
    con.commit()
    return v


def _closed_count(con):
    return con.execute("SELECT COUNT(*) FROM trades WHERE status='closed'").fetchone()[0]


def should_distill(con, every=10):
    """True when `every` NEW closed trades exist since the last lessons version."""
    n = _closed_count(con)
    last = con.execute(
        "SELECT COALESCE(MAX(n_closed_at),0) FROM lessons").fetchone()[0] or 0
    return n > 0 and (n - last) >= every


def journal_dump(con, limit=100):
    rows = con.execute(
        "SELECT dc.ts, dc.rsi, dc.adx, dc.atr, dc.hour_utc, p.direction, p.conf, p.sl_usd,"
        " t.pnl, t.lots, t.status FROM decision_context dc"
        " JOIN predictions p ON p.id = dc.pred_id"
        " LEFT JOIN trades t ON t.pred_id = dc.pred_id"
        " ORDER BY dc.ts DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for ts, rsi, adx, atr, hour, direction, conf, sl_usd, pnl, lots, status in rows:
        when = datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%m-%d %H:%M")
        if pnl is not None and status == "closed":
            r = grade_r(pnl, sl_usd, lots)
            res = f"{r:+.1f}R" if r is not None else f"pnl{pnl:+.1f}"
        else:
            res = "no trade"
        out.append(f"{when}UTC {_session(hour or 0)} {direction} conf{conf:.0f} "
                   f"rsi{rsi:.0f} adx{adx:.0f} atr{atr:.1f} -> {res}")
    return "\n".join(out)


def distill(con, run_cli, timeout=300):
    """One extra LLM call summarizing the journal into lessons. Advisory only (spec §5):
    the stored text feeds prompts, never gates. Caller is responsible for budget.acquire.

    Guards against an empty journal_dump (e.g. closed trades exist but decision_context never
    got captured for them) — sending an empty journal to the LLM would fabricate lessons from
    nothing, so bail out WITHOUT calling run_cli."""
    dump = journal_dump(con)
    if not dump.strip():
        return None
    out = (run_cli(DISTILL_PROMPT + dump, timeout) or "").strip()
    if not out:
        return None
    add_lessons(con, out[:4000], _closed_count(con))
    return out


def kb_block(con, feats, bars):
    """The full learning block appended to the predictor prompt (spec §5)."""
    lines = ["YOUR TRACK RECORD (real, from your own journal):"]
    lines += aggregates(con, bars) or ["- no scored history yet"]
    sim = similar_setups(con, feats)
    if sim:
        lines.append("Similar past setups (nearest first):")
        lines += sim
    lessons = latest_lessons(con)
    if lessons:
        lines.append("Latest lessons (self-derived):")
        lines.append(lessons)
    lines.append("History is context; judge the current setup on its own merits.")
    return "\n".join(lines)
