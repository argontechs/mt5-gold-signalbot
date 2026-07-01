from src.signal import score

BASE = dict(ema_fast=10, ema_slow=9, rsi=55, adx=30, h1_trend=1,
            hour=13, broke_high=False, broke_low=False)


def test_trend_long_confluence_triggers():
    # H1 up + M15 fast>slow + trending regime, in session -> long >= 2
    assert score(BASE) >= 2


def test_out_of_session_blocks_entry():
    row = {**BASE, "hour": 3}
    assert score(row) == 0


def test_mean_reversion_only_when_ranging():
    # Ranging (adx<20), RSI oversold, no H1 trend -> long bias from MR
    row = {**BASE, "adx": 15, "rsi": 20, "h1_trend": 0,
           "ema_fast": 9, "ema_slow": 10}
    assert score(row) >= 1
    # Same oversold reading but trending regime -> MR suppressed
    row_trend = {**row, "adx": 30}
    assert score(row_trend) < score(row)
