"""MT5 read helpers (recent_df, resolve_symbol) — moved out of bot/run.py.

These are the ONLY MT5/pandas-facing read helpers the bots share. They are import-heavy
(pandas + src.indicators) and MT5-facing, so the READ-ONLY signal surface imports them
LAZILY (inside main), never at module top — that keeps bot/signalbot.py's top-level import
graph provably free of pandas/MetaTrader5 (see tools/check_readonly_imports.py). This module
holds NO order code.
"""
import pandas as pd

from src.indicators import add_indicators


def resolve_symbol(mt5, preferred="XAUUSD"):
    """Use `preferred` if the broker has it, else find the first XAU/GOLD symbol."""
    if mt5.symbol_info(preferred) is not None:
        return preferred
    for s in (mt5.symbols_get() or []):
        if "XAU" in s.name.upper() or "GOLD" in s.name.upper():
            return s.name
    return preferred


def recent_df(mt5, sym, n=260):
    rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_H1, 0, n)
    if rates is None or len(rates) < 60:
        return None
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
    df = df.rename(columns={"open": "Open", "high": "High", "low": "Low",
                            "close": "Close", "tick_volume": "Volume"}).set_index("time")
    return add_indicators(df).dropna()


if __name__ == "__main__":  # self-check with a FAKE mt5 (needs pandas; run under the venv)
    class _Sym:
        def __init__(self, name):
            self.name = name

    class _FakeMT5:
        TIMEFRAME_H1 = 16385

        def __init__(self, have=("XAUUSD",), universe=("EURUSD", "XAUUSD.stp", "GOLD.m")):
            self._have = set(have)
            self._universe = [_Sym(n) for n in universe]
            self.rates = None

        def symbol_info(self, name):
            return _Sym(name) if name in self._have else None

        def symbols_get(self):
            return list(self._universe)

        def copy_rates_from_pos(self, sym, tf, start, n):
            return self.rates

    # resolve_symbol: preferred present, USD-gold fallback, and preferred returned when none match
    assert resolve_symbol(_FakeMT5(have=("XAUUSD",))) == "XAUUSD"
    assert resolve_symbol(_FakeMT5(have=(), universe=("EURUSD", "XAUUSD.stp"))) == "XAUUSD.stp"
    assert resolve_symbol(_FakeMT5(have=(), universe=("EURUSD", "GBPUSD")), "XAUUSD") == "XAUUSD"

    # recent_df guards: None rates and too-few bars both return None
    m = _FakeMT5(have=("XAUUSD",))
    m.rates = None
    assert recent_df(m, "XAUUSD") is None
    m.rates = [dict(time=i * 3600, open=1, high=1, low=1, close=1, tick_volume=1) for i in range(10)]
    assert recent_df(m, "XAUUSD") is None

    # recent_df happy path: 120 synthetic bars -> indicator columns present after dropna
    m.rates = [dict(time=i * 3600, open=4000 + i * 0.5, high=4000 + i * 0.5 + 2,
                    low=4000 + i * 0.5 - 2, close=4000 + i * 0.5 + 0.5, tick_volume=100 + i)
               for i in range(120)]
    df = recent_df(m, "XAUUSD")
    assert df is not None and len(df) > 0, df
    assert {"ema_fast", "ema_slow", "atr", "rsi", "adx"}.issubset(df.columns), list(df.columns)
    print("mt5read self-check OK:", len(df), "bars after indicators")
