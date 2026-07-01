"""Confluence scoring: trend-continuation + breakout + regime-gated mean-reversion,
behind a session filter. Positive score = long bias, negative = short. Enter at |score|>=2."""


def score(row, session_hours=range(7, 17), adx_trend=25, adx_range=20):
    if row["hour"] not in session_hours:
        return 0  # session filter: only trade active hours

    s = 0
    trending = row["adx"] >= adx_trend
    ranging = row["adx"] <= adx_range

    # Trend-continuation (weight 2): H1 bias + M15 EMA alignment, only when trending.
    if trending:
        if row["h1_trend"] > 0 and row["ema_fast"] > row["ema_slow"]:
            s += 2
        elif row["h1_trend"] < 0 and row["ema_fast"] < row["ema_slow"]:
            s -= 2

    # Breakout (weight 1): session break, only when not ranging.
    if not ranging:
        if row["broke_high"]:
            s += 1
        if row["broke_low"]:
            s -= 1

    # Mean-reversion (weight 1): ONLY when ranging (gold trends, so keep it small).
    if ranging:
        if row["rsi"] <= 25:
            s += 1
        elif row["rsi"] >= 75:
            s -= 1

    return s
