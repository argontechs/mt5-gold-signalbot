# XAUUSD Automated Confluence Bot — Design Spec

**Date:** 2026-07-01
**Owner:** personal use (single account)
**Status:** design approved, pre-implementation

## Goal

A fully automated trading bot for **XAUUSD.stp** (gold) on the owner's live
MT5 account at broker **STMarket**. The bot reads live data, decides on its own,
and opens/manages/closes trades with no human in the loop — subject to strict,
tested risk controls. Personal use only.

## Hard constraints (these shape everything)

- The `MetaTrader5` Python package is **Windows-only**. It is a thin RPC bridge
  to a **running, logged-in MT5 desktop terminal** on the same machine.
- Runtime: **ForexVPS.net "Core" Windows Server 2022 VPS** (Singapore, 2 vCPU /
  4 GB / 100 GB, IP 38.48.127.70). Code is authored on the owner's Mac and run
  on the VPS.
- Credentials never live in code. The owner logs into MT5 manually; the bot
  attaches to that session (`mt5.initialize()`).
- Symbol is `XAUUSD.stp` (STP-execution gold feed), resolved defensively at
  startup — never hardcoded blindly.

## Confirmed live specs (Phase 0 passed, 2026-07-01)

Python↔MT5 pipe verified against the live account. Discovered:
- Account #30157, STMarket-Live, USD, **equity ≈ $394**, leverage 1:2000.
- `XAUUSD.stp`: digits 2, point 0.01, **contract 100 oz/lot**, min lot 0.01,
  step 0.01. filling_mode bitmask **3** (FOK+IOC both allowed).
  trade_stops_level **0** (no broker-imposed min stop). Spread ~38 points.
- Current volatility: M15 ranges ~$10, H1 ~$15 (very active).

**Account-size constraint (matters for live, not for build/demo):** at min lot
0.01, risk ≈ $1 per $1 of stop distance. With realistic $3–8 gold stops, the
minimum position forces ~0.75–2% risk/trade on a $394 account — above the 0.5%
target. To run 0.5% with proper stops, fund to ~$1,000–1,500 before Phase 5.
Phases 1–4 (backtest/demo) are unaffected.

## Scope

- **In:** one symbol, one process, fully automated execution, confluence-based
  rule engine, risk management, circuit breakers, full backtest→demo→live
  validation pipeline.
- **Out (deferred):** Telegram/alerts, web dashboard, ML/LLM decision layers,
  multi-symbol, news-sentiment inputs. Add only after a real edge is proven.

## Timeframe decision (M15/H1 primary — but data decides)

Primary design target: **M15 entries filtered by the H1 trend.** The owner has
raised M1/M5 scalping as potentially more profitable. Rather than argue belief,
**Phase 1 backtesting will run the same strategy across M5, M15, and H1 with
realistic costs (spread + commission + variable slippage) and pick whichever
nets the most after costs.**

Prior from research (one credible 8,693-trade XAUUSD study + gold microstructure
facts): friction is a fixed per-trade cost (~$0.15–0.40 spread + ~$7 round-trip
commission + 3–10 pt slippage). On M1, that friction is 20–60% of a typical
target; on M15/H1 it is 2–6%. So faster timeframes multiply trade count but
collapse net edge-per-trade — usually below zero for retail setups. Expectation
is M15/H1 wins net; the backtest is what actually settles it. If M5 genuinely
survives costs, we use it.

## Architecture

A single, boring, **new-bar-driven** Python process on the VPS. Not tick-driven.
When a fresh M15 candle closes, the bot wakes, decides once, acts, sleeps. Local
SQLite for state + trade log. No DB server, no web app, no microservices.

**Loop:** M15 bar closes → pull M15 + H1 data → each strategy votes → regime
gate → weighted confluence score → risk + circuit-breaker checks → size &
execute → manage open positions → log → wait for next closed bar.

## Components (each a small, single-purpose module)

1. **connection** — `initialize`/`login`/`shutdown`; health gate
   (`connected` + `trade_allowed`); auto-reconnect with exponential backoff;
   resolve `XAUUSD.stp` and read its specs (digits, point, volume_min/step,
   contract_size, filling_mode bitmask, trade_stops_level).
2. **data** — fetch M15 + H1 candles (`copy_rates_from_pos`); detect a genuinely
   *closed* new bar (compare `rates[-2]['time']` to stored value); UTC-correct
   (broker server clock is usually UTC+2/+3 — build UTC-aware datetimes).
3. **strategies** — each returns a vote (+1 / −1 / 0) and a weight:
   - **H1 trend filter** (50-EMA slope; ADX>25 secondary) → *soft bias*, no veto.
   - **M15 trend-continuation** (EMA 9/21 or 21/50 aligned with H1) → primary trigger.
   - **Session opening-range breakout** (London/NY open, in-session only).
   - **RSI(14) 75/25 mean-reversion** → small weight, *only when ranging*.
   - **Pivots / S-R** → level & stop-placement engine.
   - **ICT** → only mechanically-definable parts (FVG, liquidity sweep),
     backtested like any other rule. Discretionary "order block" narrative excluded.
4. **confluence** — weighted score with **one cutoff** (net ≥ 2); one signal per
   category (trend/momentum/volatility/structure); thresholds in **ATR units**,
   not fixed pips, to reduce curve-fitting.
5. **regime** — EMA slope primary + ADX secondary; 3–5 bar persistence rule to
   avoid flip-flop whipsaw.
6. **risk** — fixed-fractional sizing on current equity;
   `Lots = Risk_$ / (stop_distance_$ × 100)` rounded down to `volume_step`;
   stop = 2×ATR(14); target = 2R; **spread guard** (skip if spread > 2–3× normal);
   **news blackout** (NFP/CPI/FOMC); **session filter**; weekend-gap /
   Wednesday-triple-swap awareness. Starts at **0.25–0.5% risk/trade**.
7. **execution** — `order_check` → `order_send`; filling mode derived from the
   symbol's bitmask (top cause of rejects); magic number stamped; deviation set;
   SL/TP as absolute prices respecting `trade_stops_level`; retcode handling with
   capped retries on requotes (10004/10020/10021).
8. **position_manager** — track only our trades by magic; breakeven/trailing; exits.
9. **circuit_breaker** — daily loss cap **−3%**; cut size after 3 consecutive
   losses; hard kill switch (flatten + block new orders).
10. **config** — every tunable in one file (symbol, risk %, EMA periods, ATR mult,
    session windows, blackout list). No credentials.

## Risk defaults (from research)

- Risk/trade: 0.25–0.5% while proving; 1% only after months of consistency.
- Stop: 2.0×ATR(14). Target: 2:1 R:R. Contract size: 1 lot = 100 oz.
- Compute P&L in raw $/oz (`move$ × 100`), never in ambiguous "pips".
- Daily kill switch: −3%. Cut size / stop after 3 consecutive losses.
- Flat around NFP/CPI/FOMC and the weekly open/close.

## Validation pipeline (non-negotiable)

| Phase | What | Gate |
|---|---|---|
| 0 | Connection test — print live `XAUUSD.stp` tick + M15/H1 candles | Real numbers appear |
| 1 | Build strategy; backtest in `backtesting.py` on MT5 history with spread+commission+slippage, no look-ahead; **compare M5/M15/H1 net of cost** | Positive expectancy; pick best net timeframe |
| 2 | Out-of-sample holdout + walk-forward (`vectorbt`) | Holds up on unseen data |
| 3 | MT5 Strategy Tester, "every tick based on real ticks", on STMarket | Survives realistic fills |
| 4 | Demo forward-test on live feed, several weeks | Live behavior matches backtest |
| 5 | Tiny live — 0.01 lot / 0.25% risk | Scale only after weeks of consistency |

Anti-overfitting guardrails: ≤6 optimized parameters; pick a stable parameter
*plateau* not the peak; validate across bull AND flat/bear gold periods
(2022–2026 was a bull market — long-side results flatter). If backtests show no
edge, the correct outcome is "do not run live."

## Honest expectation

Expect a ~40–55% win rate. Profit (if any) comes from cutting losers fast,
letting 2R winners run, and circuit breakers capping bad days — not prediction.
Most of the value is in Phases 0–4 proving whether an edge exists *before* real
money is at risk.
