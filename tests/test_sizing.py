from src.sizing import lots


def test_basic_risk_sizing():
    # $5000 acct, 1% = $50 risk, $6.50 stop -> 50/(6.5*100)=0.0769 -> floor 0.07
    assert lots(5000, 1.0, 6.50) == 0.07


def test_rounds_down_to_step():
    assert lots(1000, 0.5, 5.0) == 0.01  # 5/(5*100)=0.01 exactly


def test_micro_account_returns_zero_when_min_lot_too_risky():
    # $394 acct, 0.5% = $1.97 risk, $8 stop: min 0.01 lot risks $8 > budget -> 0
    assert lots(394, 0.5, 8.0) == 0.0
