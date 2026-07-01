from src.data import load_candles


def test_load_candles_shape_and_index(tmp_path):
    csv = tmp_path / "x.csv"
    csv.write_text(
        "time,open,high,low,close,tick_volume,spread\n"
        "2026-07-01 08:00:00+00:00,3971.79,3978.28,3959.97,3975.82,100,38\n"
        "2026-07-01 09:00:00+00:00,3975.78,3984.43,3969.44,3979.37,120,40\n"
    )
    df = load_candles(str(csv))
    assert list(df.columns) == ["Open", "High", "Low", "Close", "Volume", "spread"]
    assert str(df.index.tz) == "UTC"
    assert df.index.is_monotonic_increasing
    assert df.iloc[0]["Close"] == 3975.82
