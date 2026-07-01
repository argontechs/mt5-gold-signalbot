"""Live performance dashboard (Mac) — a zero-dependency local web page that reads the
trade journal and shows how the bot is doing: P&L, win rate, equity curve, recent trades,
and the latest LLM call + why. Auto-refreshes. Run:  python bot/dashboard.py  -> :8787
"""
import http.server
import socketserver
from datetime import datetime, timezone
from bot import journal

PORT = 8787


def _fmt(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%m-%d %H:%M") if ts else "—"


def _equity_svg(curve, w=680, h=140):
    if len(curve) < 2:
        return f'<svg width="{w}" height="{h}"></svg>'
    ys = [p["equity"] for p in curve]
    lo, hi = min(ys), max(ys)
    rng = (hi - lo) or 1
    pts = " ".join(f"{i/(len(ys)-1)*w:.1f},{h-8-(y-lo)/rng*(h-16):.1f}" for i, y in enumerate(ys))
    color = "#3ddc84" if ys[-1] >= 0 else "#ff5c5c"
    zero_y = h - 8 - (0 - lo) / rng * (h - 16)
    return (f'<svg width="{w}" height="{h}">'
            f'<line x1="0" y1="{zero_y:.1f}" x2="{w}" y2="{zero_y:.1f}" stroke="#333" stroke-dasharray="4"/>'
            f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{pts}"/></svg>')


def render(db=journal.DEFAULT_DB):
    con = journal.connect(db)
    s = journal.stats(con)
    trades = con.execute("SELECT ts_open,direction,lots,entry,exit_price,pnl,status "
                         "FROM trades ORDER BY id DESC LIMIT 15").fetchall()
    pred = con.execute("SELECT ts,direction,conf,sl_usd,tp_usd,reasoning "
                       "FROM predictions ORDER BY id DESC LIMIT 1").fetchone()
    pnl = s["total_pnl"]
    pnl_col = "#3ddc84" if pnl >= 0 else "#ff5c5c"

    rows = ""
    for ts, d, lots, entry, exitp, tp, st in trades:
        if st == "closed":
            pcol = "#3ddc84" if (tp or 0) > 0 else "#ff5c5c"
            pnl_txt = f"{tp:+.2f}"
            exit_txt = f"{exitp:.2f}" if exitp is not None else "—"
        else:
            pcol, pnl_txt, exit_txt = "#999", "open", "—"
        rows += (f"<tr><td>{_fmt(ts)}</td><td>{d}</td><td>{lots}</td>"
                 f"<td>{entry:.2f}</td><td>{exit_txt}</td>"
                 f"<td style='color:{pcol}'>{pnl_txt}</td></tr>")

    pred_card = "<i>no prediction yet</i>"
    if pred:
        pts, pd_, pc, psl, ptp, pwhy = pred
        pred_card = (f"<b>{pd_}</b> &nbsp; conf {pc:.0f}% &nbsp; SL ${psl:.0f} / TP ${ptp:.0f}"
                     f"<br><span class='muted'>{_fmt(pts)} — {pwhy or ''}</span>")

    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta http-equiv="refresh" content="30"><title>Gold Bot</title>
<style>
body{{background:#0d0f14;color:#e6e6e6;font:14px/1.5 -apple-system,Segoe UI,sans-serif;margin:0;padding:28px;}}
h1{{font-size:16px;color:#9aa4b2;font-weight:600;letter-spacing:.5px;margin:0 0 18px;}}
.grid{{display:flex;gap:16px;flex-wrap:wrap;margin-bottom:22px;}}
.card{{background:#161a22;border:1px solid #222836;border-radius:12px;padding:16px 20px;}}
.big{{font-size:30px;font-weight:700;}}
.label{{font-size:11px;color:#7d8794;text-transform:uppercase;letter-spacing:.8px;}}
.muted{{color:#7d8794;}}
table{{width:100%;border-collapse:collapse;font-size:13px;}}
th,td{{text-align:left;padding:7px 10px;border-bottom:1px solid #1e2430;}}
th{{color:#7d8794;font-weight:500;font-size:11px;text-transform:uppercase;}}
.tag{{display:inline-block;padding:2px 8px;border-radius:6px;background:#1e2430;color:#9aa4b2;font-size:11px;}}
</style></head><body>
<h1>XAUUSD LLM BOT — DEMO <span class="tag">paper / not live money</span></h1>
<div class="grid">
  <div class="card"><div class="label">Net P&amp;L</div><div class="big" style="color:{pnl_col}">${pnl:+.2f}</div></div>
  <div class="card"><div class="label">Win rate</div><div class="big">{s['win_rate']:.0f}%</div></div>
  <div class="card"><div class="label">Closed trades</div><div class="big">{s['closed_trades']}</div></div>
  <div class="card"><div class="label">Open</div><div class="big">{s['open_trades']}</div></div>
  <div class="card"><div class="label">Avg / trade</div><div class="big">${s['avg_pnl']:+.2f}</div></div>
</div>
<div class="card" style="margin-bottom:22px"><div class="label">Equity curve</div>{_equity_svg(s['equity_curve'])}</div>
<div class="card" style="margin-bottom:22px"><div class="label">Latest prediction</div><div style="margin-top:8px">{pred_card}</div></div>
<div class="card"><div class="label">Recent trades</div>
<table><tr><th>Time</th><th>Dir</th><th>Lots</th><th>Entry</th><th>Exit</th><th>P&amp;L</th></tr>{rows or '<tr><td colspan=6 class=muted>no trades yet</td></tr>'}</table></div>
<p class="muted" style="margin-top:16px">auto-refreshes every 30s · go-live is gated on results beating a coin flip after cost, not on the calendar</p>
</body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(render().encode())

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print(f"Dashboard live at  http://localhost:{PORT}")
    socketserver.TCPServer(("", PORT), Handler).serve_forever()
