from src.scalper import scalp_score

BASE = dict(rsi2=50, hour=13)


def test_oversold_snapback_long():
    assert scalp_score({**BASE, "rsi2": 3}) == 1


def test_overbought_snapback_short():
    assert scalp_score({**BASE, "rsi2": 98}) == -1


def test_session_gate():
    assert scalp_score({**BASE, "rsi2": 3, "hour": 2}) == 0
