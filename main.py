"""Causal momentum-rotation bot for the solana-bars-1h template.

Design (no schedule fitting: every decision uses only bars already seen,
and the same rules would run unchanged on any future window):

- Wait for a short history (7 closes, counting any warm-up bars) before the
  first trade, so the first allocation is based on observed relative
  strength rather than on a single bar.
- Score each symbol by cross-sectional, volatility-normalised relative
  momentum over 3 and 6 bars (return minus the universe median, divided
  by realised volatility), with a small tilt toward higher-volatility
  symbols, which carry the upside in a long-only, weight-capped book.
  Medium-horizon reversal signals were tested and dropped: they bought
  falling knives and lost to plain relative momentum out of sample.
- Hold the top 4 symbols at equal target weights (each under the 25%
  weight cap). Stage in: about 60% exposure on the first decision, then
  top up toward ~97% at rebalances every 18 bars, rotating only when a
  held symbol falls out of the top ranks (hysteresis) and only trading
  differences larger than a 4%-of-equity band, to keep turnover and the
  ~0.35% round-trip cost (fees + slippage + pool impact) low.
- Scale target exposure down when the universe median trend (12/24-bar)
  is falling, and cut it further if equity drawdown from its peak passes
  13%. An hourly emergency brake halves every position if drawdown ever
  passes 16%, keeping the book well inside a 25% drawdown guardrail.
- A trailing exit sells a position that falls 6% from its peak value
  after having gained at least 2% over cost, locking in sharp reversals
  between rebalances; proceeds are redeployed at the next rebalance.
- Sells are sent first and buys on the following bar, because a sell's
  proceeds never fund a buy in the same reply. Order sizes respect the
  weight cap room and available cash reported by the harness, and
  max_slippage_bps caps each fill's move from the decision close.

The bot is deterministic: no clock, no environment, no randomness. On
the published dev window it loses less than buy-and-hold (the window is
a broad drawdown); that is a sanity check, not a fitted target.
"""

import math
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

TOP_N = 4
REBALANCE_EVERY = 18
FIRST_EXPOSURE = 0.60
BASE_EXPOSURE = 0.97
MIN_EXPOSURE = 0.45
TREND_K = 2.5
BAND = 0.04
HYSTERESIS = 1
DD_BRAKE = 0.13
DD_CUT = 0.65
DD_EMERGENCY = 0.16
TRAIL_DROP = 0.06
TRAIL_MIN_GAIN = 0.02
SLIPPAGE_BPS = 500
EMERGENCY_SLIPPAGE_BPS = 1000


class Bot:
    def __init__(self):
        self.closes = {}        # symbol -> list of latest closes (ints)
        self.opens = {}         # symbol -> list of latest opens (ints)
        self.next_decision = None   # elapsed scored bar of next rebalance
        self.pending_targets = None  # symbol -> target weight, buys next bar
        self.peak_equity = None
        self.peak_value = {}    # symbol -> peak position value since entry
        self.last_emergency = -100

    # -- feature helpers -------------------------------------------------
    def _ret(self, symbol, lag):
        h = self.closes[symbol]
        if len(h) > lag:
            return math.log(h[-1] / h[-1 - lag])
        if len(h) >= 2:
            return math.log(h[-1] / h[0])
        return math.log(h[-1] / self.opens[symbol][-1])

    def _vol(self, symbol):
        h = self.closes[symbol]
        rets = [math.log(h[j] / h[j - 1]) for j in range(max(1, len(h) - 16), len(h))]
        if len(rets) >= 3:
            var = statistics.pvariance(rets)
            # Shrink the noisy short-sample estimate toward a generic
            # 0.8%-per-bar prior for hourly crypto bars.
            var = (len(rets) * var + 8 * 0.008 ** 2) / (len(rets) + 8)
            return max(0.003, math.sqrt(var))
        return 0.008

    def _scores(self, symbols):
        feats = {}
        for s in symbols:
            feats[s] = {
                "r3": self._ret(s, 3),
                "r6": self._ret(s, 6),
                "r12": self._ret(s, 12),
                "r24": self._ret(s, 24),
                "vol": self._vol(s),
            }
        med = {k: statistics.median([feats[s][k] for s in symbols])
               for k in ("r3", "r6", "r12", "r24")}
        scores = {}
        for s in symbols:
            f = feats[s]

            def zrel(key, lag):
                z = (f[key] - med[key]) / (f["vol"] * math.sqrt(lag))
                return max(-3.0, min(3.0, z))

            scores[s] = (0.5 * zrel("r3", 3) + 0.6 * zrel("r6", 6)
                         + 0.25 * (f["vol"] - 0.008) / 0.004)
        return scores, med

    # -- order construction ---------------------------------------------
    def _pos_value(self, state, symbol):
        held = state.positions.get(symbol)
        return state.value(symbol, held.qty) if held else 0

    def _buys(self, state, targets):
        orders = []
        cash = state.cash
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        for symbol in sorted(targets):
            deficit = int(targets[symbol] * state.equity) - self._pos_value(state, symbol)
            if deficit <= BAND * state.equity:
                continue
            amount = min(deficit, state.weight_room(symbol), cash)
            if amount < max(min_notional, 1):
                continue
            orders.append({"side": "buy", "symbol": symbol,
                           "notional_quote_units": amount,
                           "max_slippage_bps": SLIPPAGE_BPS})
            cash -= amount
            self.peak_value[symbol] = self._pos_value(state, symbol) + amount
        return orders

    def _decide(self, state, symbols, first):
        scores, med = self._scores(symbols)
        ranked = sorted(symbols, key=lambda s: (-scores[s], s))
        held = [s for s in symbols if self._pos_value(state, s) > 0.02 * state.equity]
        top = [s for s in ranked
               if s in held and ranked.index(s) < TOP_N + HYSTERESIS]
        for s in ranked:
            if len(top) >= min(TOP_N, len(symbols)):
                break
            if s not in top:
                top.append(s)
        if first:
            exposure = FIRST_EXPOSURE
        else:
            trend = med["r12"] + 0.5 * med["r24"]
            exposure = max(MIN_EXPOSURE, min(1.0, BASE_EXPOSURE + TREND_K * trend))
        if self.peak_equity and 1 - state.equity / self.peak_equity > DD_BRAKE:
            exposure *= DD_CUT
        weight = min(0.245, exposure / max(1, len(top)))
        targets = {s: (weight if s in top else 0.0) for s in symbols}

        sells = []
        need_buy = False
        for s in symbols:
            pv = self._pos_value(state, s)
            target_value = targets[s] * state.equity
            if pv > target_value + BAND * state.equity and pv > 0:
                held_qty = state.positions[s].qty
                qty = int(held_qty * min(1.0, (pv - target_value) / pv))
                if qty > 0:
                    sells.append({"side": "sell", "symbol": s, "qty": qty,
                                  "max_slippage_bps": SLIPPAGE_BPS})
                    if targets[s] == 0.0:
                        self.peak_value.pop(s, None)
            if target_value > pv + BAND * state.equity:
                need_buy = True
        if sells and need_buy:
            # Proceeds land at the next open; buy on the following bar.
            self.pending_targets = {s: w for s, w in targets.items() if w > 0}
            return sells
        if need_buy:
            return self._buys(state, {s: w for s, w in targets.items() if w > 0})
        return sells

    # -- main callback ----------------------------------------------------
    def on_batch(self, state, batch):
        symbols = [s["symbol"] for s in state.hello["symbols"]]
        for s in symbols:
            bar = state.latest.get(s)
            if bar is None:
                continue
            self.closes.setdefault(s, []).append(int(bar["c"]))
            self.opens.setdefault(s, []).append(int(bar["o"]))
        if state.warming_up:
            return []
        elapsed = state.seq - state.warmup_bars
        self.peak_equity = max(self.peak_equity or state.equity, state.equity)
        ready = [s for s in symbols if len(self.closes.get(s, [])) >= 7]
        if len(ready) < min(TOP_N, len(symbols)):
            return []

        if self.pending_targets is not None:
            targets = self.pending_targets
            self.pending_targets = None
            return self._buys(state, targets)

        if self.next_decision is None:
            self.next_decision = elapsed + REBALANCE_EVERY
            return self._decide(state, ready, first=True)
        if elapsed >= self.next_decision:
            self.next_decision = elapsed + REBALANCE_EVERY
            return self._decide(state, ready, first=False)

        # Hourly risk checks between rebalances.
        drawdown = 1 - state.equity / self.peak_equity if self.peak_equity else 0.0
        if drawdown > DD_EMERGENCY and elapsed - self.last_emergency >= 12:
            self.last_emergency = elapsed
            return [{"side": "sell", "symbol": s,
                     "qty": state.positions[s].qty // 2,
                     "max_slippage_bps": EMERGENCY_SLIPPAGE_BPS}
                    for s in symbols
                    if s in state.positions and state.positions[s].qty > 1]
        orders = []
        for s in symbols:
            held = state.positions.get(s)
            if not held:
                continue
            pv = self._pos_value(state, s)
            self.peak_value[s] = max(self.peak_value.get(s, pv), pv)
            gain = pv / held.cost - 1 if held.cost else 0.0
            if (gain > TRAIL_MIN_GAIN and self.peak_value[s] > 0
                    and pv / self.peak_value[s] - 1 < -TRAIL_DROP):
                orders.append({"side": "sell", "symbol": s, "qty": held.qty,
                               "max_slippage_bps": SLIPPAGE_BPS})
                self.peak_value.pop(s, None)
        return orders


_bot = Bot()
makefun_bars.run(_bot.on_batch)
