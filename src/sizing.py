"""Risk-based position sizing for XAUUSD, with a micro-account guard.

At 0.01 lot (1 oz), $1 of stop distance = $1 of risk. Lots round DOWN to `step`;
if even the minimum lot exceeds the risk budget, return 0.0 (no trade)."""
import math


def lots(equity, risk_pct, stop_distance_usd, contract=100,
         min_lot=0.01, step=0.01, max_lot=1000.0):
    if stop_distance_usd <= 0:
        return 0.0
    risk_budget = equity * (risk_pct / 100.0)
    raw = risk_budget / (stop_distance_usd * contract)
    stepped = math.floor(raw / step) * step
    if stepped < min_lot:
        # Can we afford the minimum lot within budget? If not, skip the trade.
        if min_lot * stop_distance_usd * contract <= risk_budget:
            return min_lot
        return 0.0
    return round(min(stepped, max_lot), 2)
