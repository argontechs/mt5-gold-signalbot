# XAUUSD Bot — Phase 1: Data + Backtest Harness Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a backtesting harness that answers one question — *does the confluence strategy have a tradeable edge on XAUUSD, and on which timeframe (M5 vs M15 vs H1)?* — using real STMarket history with realistic costs.

**Architecture:** Data is exported once from MT5 on the VPS to CSV and transferred to the Mac. All strategy development and backtesting runs on the Mac (fast iteration, no MT5 dependency — backtests only need the CSV candles). Deterministic logic (signals, sizing) is unit-tested; strategy *performance* is judged empirically by the backtest. Nothing here touches live money or places orders.

**Tech Stack:** Python 3.12 (venv), pandas, numpy, `ta` (indicators), `backtesting` (backtesting.py), pytest. The MT5 export script runs on the Windows VPS with the `MetaTrader5` package.

## Global Constraints

- Symbol: `XAUUSD.stp`. Contract size 100 oz/lot. point = 0.01. min lot 0.01, step 0.01. (Confirmed Phase 0.)
- All candle times are **UTC epoch seconds** from MT5; convert with `pd.to_datetime(t, unit='s', utc=True)`. Broker server clock is UTC+2/+3 — never assume local time.
- Realistic costs are **mandatory** in every backtest: spread (~38 points = $0.38 observed), commission, and slippage. A backtest without costs is a lie.
- No look-ahead: decide on bar `t`'s close, fill at bar `t+1`'s open. Use `.shift(1)` on signals.
- Primary timeframe M15 (entries) + H1 (trend filter). M5 is tested for comparison per the owner's request — data decides.
- ≤6 optimized parameters. Prefer ATR-relative thresholds over fixed pips.
- Money math in raw $/oz: `pnl_per_lot = price_move($) * 100`. Never "pips".

---

### Task 1: Project setup + historical data export

**Files:**
- Create: `tools/export_history.py` (runs on VPS)
- Create: `.gitignore`, `requirements.txt`
- Create (output): `data/XAUUSD_M5.csv`, `data/XAUUSD_M15.csv`, `data/XAUUSD_H1.csv`

**Interfaces:**
- Produces: three CSVs with columns `time,open,high,low,close,tick_volume,spread` (time = UTC ISO string), consumed by Task 2's loader.

- [ ] **Step 1: Init repo and env on the Mac**

```bash
cd ~/Desktop/mt5
git init
brew install python@3.12          # if not already present
/opt/homebrew/bin/python3.12 -m venv .venv
source .venv/bin/activate
printf "pandas\nnumpy\nta\nbacktesting\npytest\n" > requirements.txt
pip install -r requirements.txt
printf ".venv/\n__pycache__/\n*.pyc\ndata/\n" > .gitignore
```

- [ ] **Step 2: Write the VPS export script**

Create `tools/export_history.py` (this runs on the VPS, not the Mac):

```python
"""Export XAUUSD.stp history from MT5 to CSV. Run ON THE VPS."""
import MetaTrader5 as mt5
import pandas as pd

SYMBOL = "XAUUSD.stp"
# (label, timeframe, bar_count) — generous depth; MT5 returns what it has.
JOBS = [("M1", mt5.TIMEFRAME_M1, 300_000),
        ("M5", mt5.TIMEFRAME_M5, 200_000),
        ("M15", mt5.TIMEFRAME_M15, 100_000),
        ("H1", mt5.TIMEFRAME_H1, 40_000)]

if not mt5.initialize():
    raise SystemExit(f"initialize failed: {mt5.last_error()}")
if not mt5.symbol_select(SYMBOL, True):
    raise SystemExit(f"symbol_select failed: {mt5.last_error()}")

for label, tf, n in JOBS:
    rates = mt5.copy_rates_from_pos(SYMBOL, tf, 0, n)
    if rates is None or len(rates) == 0:
        print(f"[WARN] {label}: no data ({mt5.last_error()})")
        continue
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
    out = f"XAUUSD_{label}.csv"
    df[["time", "open", "high", "low", "close", "tick_volume", "spread"]].to_csv(out, index=False)
    print(f"[OK] {label}: {len(df)} bars -> {out}  ({df['time'].min()} .. {df['time'].max()})")

mt5.shutdown()
```

- [ ] **Step 3: Run the export on the VPS**

Transfer this script to the VPS the same base64 way as Phase 0 (the runner will provide the one-liner), then on the VPS Desktop:
```
py export_history.py
```
Expected: three `[OK]` lines reporting bar counts and date ranges.

- [ ] **Step 4: Transfer the 3 CSVs to the Mac `data/` folder**

Primary method — RDP folder redirection: in the **Windows App** on the Mac, edit the PC → **Folders** tab → add a Mac folder (e.g. `~/Desktop/mt5/data`) → reconnect. It appears on the VPS under "This PC"; copy the CSVs into it. Fallback: zip the CSVs, upload to Google Drive from the VPS browser (the runner can then pull them to `data/`).

- [ ] **Step 5: Verify and commit**

```bash
source ~/Desktop/mt5/.venv/bin/activate
python -c "import pandas as pd; [print(f, len(pd.read_csv(f))) for f in ['data/XAUUSD_M5.csv','data/XAUUSD_M15.csv','data/XAUUSD_H1.csv']]"
git add tools/export_history.py requirements.txt .gitignore
git commit -m "feat: MT5 history export script + project setup"
```
Expected: three filenames with non-zero row counts. (`data/` is gitignored — raw data stays local.)

---

### Task 2: Data loader

**Files:**
- Create: `src/data.py`
- Test: `tests/test_data.py`

**Interfaces:**
- Produces: `load_candles(path: str) -> pd.DataFrame` — returns a DataFrame indexed by UTC `DatetimeIndex`, columns `Open, High, Low, Close, Volume, spread` (capitalized OHLCV for backtesting.py compatibility), sorted ascending, deduplicated.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_data.py
import pandas as pd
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_data.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'src.data'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/data.py
import pandas as pd

def load_candles(path: str) -> pd.DataFrame:
    df = pd.read_csv(path, parse_dates=["time"])
    df = df.rename(columns={
        "open": "Open", "high": "High", "low": "Low",
        "close": "Close", "tick_volume": "Volume",
    })
    df = df.set_index("time").sort_index()
    df = df[~df.index.duplicated(keep="last")]
    return df[["Open", "High", "Low", "Close", "Volume", "spread"]]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_data.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/data.py tests/test_data.py
git commit -m "feat: candle CSV loader"
```

---

### Task 3: Indicator wrappers

**Files:**
- Create: `src/indicators.py`
- Test: `tests/test_indicators.py`

**Interfaces:**
- Produces: `add_indicators(df, ema_fast=9, ema_slow=21, atr_n=14, rsi_n=14, adx_n=14) -> pd.DataFrame` — returns a copy with added columns `ema_fast, ema_slow, atr, rsi, adx`. Uses the `ta` library (do not hand-roll). Consumed by Tasks 4 and 6.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_indicators.py
import numpy as np, pandas as pd
from src.indicators import add_indicators

def _synth(n=300):
    idx = pd.date_range("2026-01-01", periods=n, freq="15min", tz="UTC")
    close = pd.Series(np.linspace(3900, 4000, n), index=idx)
    return pd.DataFrame({"Open": close, "High": close + 2,
                         "Low": close - 2, "Close": close,
                         "Volume": 100, "spread": 38}, index=idx)

def test_indicator_columns_present_and_finite():
    out = add_indicators(_synth())
    for col in ["ema_fast", "ema_slow", "atr", "rsi", "adx"]:
        assert col in out.columns
    tail = out.iloc[50:]  # after warmup
    assert tail[["ema_fast", "ema_slow", "atr", "rsi"]].notna().all().all()
    # On a steady uptrend, fast EMA sits above slow EMA and RSI is high.
    assert out["ema_fast"].iloc[-1] > out["ema_slow"].iloc[-1]
    assert out["rsi"].iloc[-1] > 60
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_indicators.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'src.indicators'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/indicators.py
import pandas as pd
from ta.trend import EMAIndicator, ADXIndicator
from ta.momentum import RSIIndicator
from ta.volatility import AverageTrueRange

def add_indicators(df, ema_fast=9, ema_slow=21, atr_n=14, rsi_n=14, adx_n=14):
    out = df.copy()
    out["ema_fast"] = EMAIndicator(out["Close"], window=ema_fast).ema_indicator()
    out["ema_slow"] = EMAIndicator(out["Close"], window=ema_slow).ema_indicator()
    out["atr"] = AverageTrueRange(out["High"], out["Low"], out["Close"], window=atr_n).average_true_range()
    out["rsi"] = RSIIndicator(out["Close"], window=rsi_n).rsi()
    adx = ADXIndicator(out["High"], out["Low"], out["Close"], window=adx_n)
    out["adx"] = adx.adx()
    return out
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_indicators.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/indicators.py tests/test_indicators.py
git commit -m "feat: indicator wrappers (ema/atr/rsi/adx via ta)"
```

---

### Task 4: Confluence signal function

**Files:**
- Create: `src/signal.py`
- Test: `tests/test_signal.py`

**Interfaces:**
- Consumes: a row-like dict with keys `ema_fast, ema_slow, rsi, adx, h1_trend` (h1_trend ∈ {1,-1,0}), `hour` (UTC int), plus `broke_high, broke_low` (bool, from breakout precompute).
- Produces: `score(row, session_hours=range(7,17), adx_trend=25, adx_range=20) -> int` — net confluence score (positive = long bias, negative = short). Enter long when `score >= 2`, short when `score <= -2`. Consumed by Task 6.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_signal.py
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_signal.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'src.signal'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/signal.py
def score(row, session_hours=range(7, 17), adx_trend=25, adx_range=20):
    if row["hour"] not in session_hours:
        return 0  # session filter: only trade active hours

    s = 0
    trending = row["adx"] >= adx_trend
    ranging = row["adx"] <= adx_range

    # Trend-continuation (weight 2): needs H1 bias + M15 EMA alignment + trending
    if trending:
        if row["h1_trend"] > 0 and row["ema_fast"] > row["ema_slow"]:
            s += 2
        elif row["h1_trend"] < 0 and row["ema_fast"] < row["ema_slow"]:
            s -= 2

    # Breakout (weight 1): session break, only when not ranging
    if not ranging:
        if row["broke_high"]:
            s += 1
        if row["broke_low"]:
            s -= 1

    # Mean-reversion (weight 1): ONLY when ranging (gold trends, so keep this small)
    if ranging:
        if row["rsi"] <= 25:
            s += 1
        elif row["rsi"] >= 75:
            s -= 1

    return s
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_signal.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/signal.py tests/test_signal.py
git commit -m "feat: confluence scoring (trend/breakout/regime-gated MR + session filter)"
```

---

### Task 5: Position sizing

**Files:**
- Create: `src/sizing.py`
- Test: `tests/test_sizing.py`

**Interfaces:**
- Produces: `lots(equity, risk_pct, stop_distance_usd, contract=100, min_lot=0.01, step=0.01, max_lot=1000.0) -> float` — risk-based lot size, rounded DOWN to `step`, clamped to [min_lot, max_lot]; returns `0.0` if even min_lot would exceed the risk budget. Consumed by Task 6 and (later) the live bot.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_sizing.py
from src.sizing import lots

def test_basic_risk_sizing():
    # $5000 acct, 1% = $50 risk, $6.50 stop -> 50/(6.5*100)=0.0769 -> floor 0.07
    assert lots(5000, 1.0, 6.50) == 0.07

def test_rounds_down_to_step():
    assert lots(1000, 0.5, 5.0) == 0.01  # 5/(5*100)=0.01 exactly

def test_micro_account_returns_zero_when_min_lot_too_risky():
    # $394 acct, 0.5% = $1.97 risk, $8 stop: min 0.01 lot risks $8 > budget -> 0
    assert lots(394, 0.5, 8.0) == 0.0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_sizing.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'src.sizing'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/sizing.py
import math

def lots(equity, risk_pct, stop_distance_usd, contract=100,
         min_lot=0.01, step=0.01, max_lot=1000.0):
    if stop_distance_usd <= 0:
        return 0.0
    risk_budget = equity * (risk_pct / 100.0)
    raw = risk_budget / (stop_distance_usd * contract)
    stepped = math.floor(raw / step) * step
    if stepped < min_lot:
        # Can we afford the minimum lot within budget? If not, no trade.
        if min_lot * stop_distance_usd * contract <= risk_budget:
            return min_lot
        return 0.0
    return round(min(stepped, max_lot), 2)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_sizing.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/sizing.py tests/test_sizing.py
git commit -m "feat: risk-based position sizing with micro-account guard"
```

---

### Task 6: Backtest engine

**Files:**
- Create: `src/backtest.py`
- Test: `tests/test_backtest.py` (smoke test on synthetic data)

**Interfaces:**
- Consumes: entry-timeframe DataFrame with indicators + merged `h1_trend`, `broke_high/low`, `hour`.
- Produces: `prepare(entry_df, h1_df, breakout_lookback=20) -> pd.DataFrame` (adds `h1_trend`, `broke_high`, `broke_low`, `hour`), and `run_backtest(df, spread_usd=0.38, commission=0.0007, slippage_usd=0.05, risk_pct=1.0, atr_mult=2.0, rr=2.0) -> stats` (backtesting.py `Stats`). Consumed by Task 7.

- [ ] **Step 1: Write the prepare + strategy + runner**

```python
# src/backtest.py
import numpy as np, pandas as pd
from backtesting import Backtest, Strategy
from src.indicators import add_indicators
from src.signal import score

def prepare(entry_df, h1_df, breakout_lookback=20):
    df = add_indicators(entry_df)
    h1 = add_indicators(h1_df)
    # H1 trend = sign of EMA50 slope over 3 bars (soft bias).
    h1_ema50 = h1["Close"].ewm(span=50, adjust=False).mean()
    h1_trend = np.sign(h1_ema50 - h1_ema50.shift(3)).fillna(0)
    # Merge H1 trend onto entry bars (as-of: last known closed H1 value).
    df["h1_trend"] = h1_trend.reindex(df.index, method="ffill").fillna(0).astype(int)
    hi = df["High"].rolling(breakout_lookback).max().shift(1)
    lo = df["Low"].rolling(breakout_lookback).min().shift(1)
    df["broke_high"] = df["Close"] > hi
    df["broke_low"] = df["Close"] < lo
    df["hour"] = df.index.hour
    return df.dropna()

class Confluence(Strategy):
    risk_pct = 1.0
    atr_mult = 2.0
    rr = 2.0

    def init(self):
        pass

    def next(self):
        if self.position:
            return
        i = len(self.data) - 1
        row = dict(ema_fast=self.data.ema_fast[-1], ema_slow=self.data.ema_slow[-1],
                   rsi=self.data.rsi[-1], adx=self.data.adx[-1],
                   h1_trend=int(self.data.h1_trend[-1]), hour=int(self.data.hour[-1]),
                   broke_high=bool(self.data.broke_high[-1]),
                   broke_low=bool(self.data.broke_low[-1]))
        s = score(row)
        atr = self.data.atr[-1]
        if atr <= 0:
            return
        stop_dist = self.atr_mult * atr
        price = self.data.Close[-1]
        if s >= 2:
            sl = price - stop_dist
            tp = price + self.rr * stop_dist
            self.buy(sl=sl, tp=tp)
        elif s <= -2:
            sl = price + stop_dist
            tp = price - self.rr * stop_dist
            self.sell(sl=sl, tp=tp)

def run_backtest(df, spread_usd=0.38, commission=0.0007, slippage_usd=0.05,
                 risk_pct=1.0, atr_mult=2.0, rr=2.0, cash=5000):
    # backtesting.py commission is a fraction of trade value; approximate the
    # per-trade $ cost (spread+slippage) as a fraction of gold price.
    approx_price = float(df["Close"].median())
    cost_frac = commission + (spread_usd + slippage_usd) / approx_price
    Confluence.risk_pct = risk_pct
    Confluence.atr_mult = atr_mult
    Confluence.rr = rr
    bt = Backtest(df, Confluence, cash=cash, commission=cost_frac,
                  trade_on_close=False, exclusive_orders=True)
    return bt.run()
```
Note: this first pass uses backtesting.py's default fractional sizing; Task 7's report reads win rate / expectancy / drawdown. Risk-based lot sizing (Task 5) is wired into the *live* bot later; for edge-detection the return profile is what matters.

- [ ] **Step 2: Write a smoke test**

```python
# tests/test_backtest.py
import numpy as np, pandas as pd
from src.backtest import prepare, run_backtest

def _synth(n, freq):
    idx = pd.date_range("2026-01-01", periods=n, freq=freq, tz="UTC")
    rng = np.random.default_rng(0)
    steps = rng.normal(0, 1, n).cumsum()
    close = pd.Series(3950 + steps, index=idx)
    return pd.DataFrame({"Open": close.shift(1).fillna(close.iloc[0]),
                         "High": close + 1.5, "Low": close - 1.5,
                         "Close": close, "Volume": 100, "spread": 38}, index=idx)

def test_backtest_runs_and_reports():
    df = prepare(_synth(2000, "15min"), _synth(500, "1h"))
    stats = run_backtest(df)
    assert "Return [%]" in stats.index
    assert stats["# Trades"] >= 0
```

- [ ] **Step 3: Run the smoke test**

Run: `python -m pytest tests/test_backtest.py -v`
Expected: PASS (runs end to end, produces a Stats object; performance on random data is meaningless — this only proves the harness works).

- [ ] **Step 4: Commit**

```bash
git add src/backtest.py tests/test_backtest.py
git commit -m "feat: backtesting.py harness (prepare + confluence strategy + cost model)"
```

---

### Task 7: Multi-timeframe comparison (the M5 vs M15 vs H1 answer)

**Files:**
- Create: `run_comparison.py`

**Interfaces:**
- Consumes: the three CSVs in `data/` and everything from Tasks 2–6.
- Produces: a printed table comparing net return, win rate, expectancy, max drawdown, # trades, and Sharpe for M5, M15, and H1 (each using H1 as the trend filter), on real data with realistic costs.

- [ ] **Step 1: Write the comparison runner**

```python
# run_comparison.py
import pandas as pd
from src.data import load_candles
from src.backtest import prepare, run_backtest

h1 = load_candles("data/XAUUSD_H1.csv")
rows = []
for label, path in [("M1", "data/XAUUSD_M1.csv"),
                    ("M5", "data/XAUUSD_M5.csv"),
                    ("M15", "data/XAUUSD_M15.csv"),
                    ("H1", "data/XAUUSD_H1.csv")]:
    entry = load_candles(path)
    df = prepare(entry, h1)
    st = run_backtest(df)
    rows.append({
        "TF": label,
        "Return%": round(st["Return [%]"], 2),
        "WinRate%": round(st["Win Rate [%]"], 1),
        "Trades": int(st["# Trades"]),
        "MaxDD%": round(st["Max. Drawdown [%]"], 1),
        "Sharpe": round(st["Sharpe Ratio"], 2),
        "Expectancy%": round(st.get("Expectancy [%]", float("nan")), 3),
    })
print(pd.DataFrame(rows).to_string(index=False))
```

- [ ] **Step 2: Run it on the real data**

Run: `python run_comparison.py`
Expected: a 3-row table. This is the empirical answer to the M5/M15/H1 question — read which timeframe nets the most *after costs*. (Hypothesis: M15/H1 beat M5 once the 38-point spread is charged. If M5 wins net, we reconsider.)

- [ ] **Step 3: Commit**

```bash
git add run_comparison.py
git commit -m "feat: M5/M15/H1 net-of-cost comparison runner"
```

---

### Task 8: Out-of-sample validation

**Files:**
- Create: `run_validation.py`

**Interfaces:**
- Consumes: the winning timeframe from Task 7.
- Produces: an in-sample (older 70%) vs out-of-sample (recent 30%) comparison on the best timeframe — the guardrail against curve-fitting. A strategy that only works in-sample is rejected.

- [ ] **Step 1: Write the validation runner**

```python
# run_validation.py
import sys
from src.data import load_candles
from src.backtest import prepare, run_backtest

TF = sys.argv[1] if len(sys.argv) > 1 else "M15"  # winner from Task 7
h1 = load_candles("data/XAUUSD_H1.csv")
df = prepare(load_candles(f"data/XAUUSD_{TF}.csv"), h1)

split = int(len(df) * 0.70)
for label, part in [("IN-SAMPLE (older 70%)", df.iloc[:split]),
                    ("OUT-OF-SAMPLE (recent 30%)", df.iloc[split:])]:
    st = run_backtest(part)
    print(f"\n{label}  [{part.index[0].date()} .. {part.index[-1].date()}]")
    print(f"  Return {st['Return [%]']:.2f}%  WinRate {st['Win Rate [%]']:.1f}%  "
          f"Trades {int(st['# Trades'])}  MaxDD {st['Max. Drawdown [%]']:.1f}%  "
          f"Sharpe {st['Sharpe Ratio']:.2f}")
```

- [ ] **Step 2: Run it on the best timeframe**

Run: `python run_validation.py M15` (or whichever TF won Task 7)
Expected: two blocks. **Decision gate:** if out-of-sample return is positive and roughly comparable to in-sample, the edge is plausible → proceed to Phase 2 (live bot plan). If out-of-sample collapses to negative, the strategy is curve-fit → iterate on the strategy (Tasks 3–6) before building anything live.

- [ ] **Step 3: Commit**

```bash
git add run_validation.py
git commit -m "feat: in-sample/out-of-sample validation split"
```

---

### Task 9: Dedicated scalping strategy (fair M1/M5 test)

**Files:**
- Create: `src/scalper.py`
- Test: `tests/test_scalper.py`
- Modify: `run_comparison.py` (add a scalper column for M1/M5)

**Interfaces:**
- Produces: `scalp_score(row, session_hours=range(7,17)) -> int` — a tight mean-reversion scalp signal: +1 when `rsi2 <= 5` (oversold snap-back), −1 when `rsi2 >= 95`, 0 otherwise, session-gated. Plus a `Scalper` backtesting.py Strategy using **1×ATR stop, 1×ATR target** (tight, fast). This is a genuine scalping design, not the trend strategy on fast bars, so the M1/M5 comparison is fair.

- [ ] **Step 1: Failing test**

```python
# tests/test_scalper.py
from src.scalper import scalp_score
BASE = dict(rsi2=50, hour=13)
def test_oversold_snapback_long():
    assert scalp_score({**BASE, "rsi2": 3}) == 1
def test_overbought_snapback_short():
    assert scalp_score({**BASE, "rsi2": 98}) == -1
def test_session_gate():
    assert scalp_score({**BASE, "rsi2": 3, "hour": 2}) == 0
```

- [ ] **Step 2: Run — expect FAIL** (`No module named 'src.scalper'`)

- [ ] **Step 3: Implement**

```python
# src/scalper.py
import numpy as np, pandas as pd
from backtesting import Strategy
from ta.momentum import RSIIndicator
from ta.volatility import AverageTrueRange

def scalp_score(row, session_hours=range(7, 17)):
    if row["hour"] not in session_hours:
        return 0
    if row["rsi2"] <= 5:
        return 1
    if row["rsi2"] >= 95:
        return -1
    return 0

def add_scalp_indicators(df, atr_n=14):
    out = df.copy()
    out["rsi2"] = RSIIndicator(out["Close"], window=2).rsi()
    out["atr"] = AverageTrueRange(out["High"], out["Low"], out["Close"], window=atr_n).average_true_range()
    out["hour"] = out.index.hour
    return out.dropna()

class Scalper(Strategy):
    def init(self):
        pass
    def next(self):
        if self.position:
            return
        atr = self.data.atr[-1]
        if atr <= 0:
            return
        s = scalp_score({"rsi2": self.data.rsi2[-1], "hour": int(self.data.hour[-1])})
        price = self.data.Close[-1]
        if s == 1:
            self.buy(sl=price - atr, tp=price + atr)
        elif s == -1:
            self.sell(sl=price + atr, tp=price - atr)
```

- [ ] **Step 4: Run — expect PASS**

- [ ] **Step 5: Add scalper to the comparison** for M1/M5 (uses `add_scalp_indicators` + `Scalper` via a `run_scalp_backtest` mirroring `run_backtest`), then commit.

```bash
git add src/scalper.py tests/test_scalper.py run_comparison.py
git commit -m "feat: dedicated M1/M5 scalping strategy for fair timeframe test"
```

## Phase 1 exit criteria

- Backtest harness runs end-to-end on real STMarket XAUUSD history with realistic costs.
- We have a clear, data-backed answer on M5 vs M15 vs H1.
- The best timeframe shows a **positive out-of-sample** result → green light to plan the live bot (Phase 2).
- If no edge survives out-of-sample: **stop**, iterate the strategy, do NOT build live execution. That's the honest outcome the whole pipeline exists to surface.
