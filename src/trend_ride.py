"""Iteration 1: trend-ride exit. Same confluence entry, but replace the fixed 2R
take-profit with an ATR trailing stop — so winners ride gold's long trends while
losers still cut at the initial stop. Exploits gold's defining trait: it trends hard."""
from backtesting import Backtest, Strategy
from src.signal import score


def add_ema200(df, span=200):
    """Iteration 2 regime filter input: long-term EMA to gate trade direction."""
    out = df.copy()
    out["ema200"] = out["Close"].ewm(span=span, adjust=False).mean()
    return out.dropna()


class ConfluenceTrail(Strategy):
    atr_mult = 2.0      # initial stop distance
    trail_mult = 3.0    # trailing distance once in the trade
    size_units = 10
    use_regime = False  # iter2: if True, only long above ema200 / short below it

    def init(self):
        pass

    def next(self):
        price = self.data.Close[-1]
        atr = self.data.atr[-1]

        # Manage open position: ratchet the stop in the trade's favour, never against.
        for t in self.trades:
            if t.is_long:
                new_sl = price - self.trail_mult * atr
                if t.sl is None or new_sl > t.sl:
                    t.sl = new_sl
            else:
                new_sl = price + self.trail_mult * atr
                if t.sl is None or new_sl < t.sl:
                    t.sl = new_sl

        if self.position or atr <= 0:
            return
        row = dict(ema_fast=self.data.ema_fast[-1], ema_slow=self.data.ema_slow[-1],
                   rsi=self.data.rsi[-1], adx=self.data.adx[-1],
                   h1_trend=int(self.data.h1_trend[-1]), hour=int(self.data.hour[-1]),
                   broke_high=bool(self.data.broke_high[-1]),
                   broke_low=bool(self.data.broke_low[-1]))
        s = score(row)
        long_ok = short_ok = True
        if self.use_regime:
            ema200 = self.data.ema200[-1]
            long_ok, short_ok = price > ema200, price < ema200
        if s >= 2 and long_ok:
            self.buy(size=self.size_units, sl=price - self.atr_mult * atr)  # no TP: trail it
        elif s <= -2 and short_ok:
            self.sell(size=self.size_units, sl=price + self.atr_mult * atr)


def run_trail(df, spread_usd=0.38, comm=0.00002, atr_mult=2.0, trail_mult=3.0,
              size_units=10, cash=1_000_000, use_regime=False):
    approx = float(df["Close"].median())
    ConfluenceTrail.atr_mult = atr_mult
    ConfluenceTrail.trail_mult = trail_mult
    ConfluenceTrail.size_units = size_units
    ConfluenceTrail.use_regime = use_regime
    bt = Backtest(df, ConfluenceTrail, cash=cash, spread=spread_usd / approx,
                  commission=comm, margin=1.0, trade_on_close=False,
                  exclusive_orders=True, finalize_trades=True)
    return bt.run()
