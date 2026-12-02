"""BTC scalp bot for make.fun btc-race-4h-20261201-1000.

Own design, tuned on the published dev window with a local backtest
(calibrated against the kit's own grade-local: v1 reproduced to ~$10).

The 1-minute bars carry almost no momentum edge and a full-size round
trip costs ~35 bps, so the bot is built the other way round:

- CORE: stay long, (nearly) always. The dev window drifts up +2.9% and
  buy-and-hold is the only robustly positive line on it, so the core buys
  the full $1,000 on the first tradeable bar and only exits everything on
  a wide 4% trailing stop (a catastrophe guard, not a trading signal).
  It re-enters only on a fresh momentum/EMA confirmation.
- SLICES: two independent $105 units of the single position trade the
  short-term noise around the core, each with its own entry price:
  a momentum slice (5-bar return) and an RSI slice. Small size keeps the
  per-trade impact near 1 bp, so the frequent fills they generate cost
  ~$0.15 each instead of ~$4 at full size. Their job is to keep the bot
  trading often (the race guardrail needs >= 20 fills per 240 bars)
  at roughly breakeven, while the core captures the drift. ($105, not
  $100: a sell must be worth at least $100 at the latest close, and a
  $100 sell computed by truncating division lands a hair under it and
  is rejected -- see SLICE_USD.)

Protocol: agent-fun/bars-replay/v1. The hello message gives the universe,
capital, caps and fees; every batch after it carries the bar that just
closed plus the fills of the orders decided on the previous batch and the
current account. Orders decided on this bar fill at the next bar's open,
so every signal is judged on closed bars only -- nothing reacts inside a
minute. No network, no wall clock, no files, no randomness: two runs on
the same data produce the same orders byte for byte.

Standard library only. Runs as: python3 -P -s main.py
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- Strategy parameters (tuned on the dev window, local backtest) -------
MIN_HISTORY = 22         # bars of closes needed before the first signal
TRAIL_BPS = 400          # core exit: sell everything 4% below the peak
SLICE_USD = 105          # one slice unit, in USDC (see the note below)
MOM_ENTRY_BPS = 6        # momentum slice: buy when the 5-bar return tops this
MOM_EXIT_BPS = -3        # momentum slice: sell when the 5-bar return drops below this
MOM_TP_BPS = 40          # momentum slice: take profit above its entry
MOM_SL_BPS = 25          # momentum slice: stop loss below its entry
RSI_LEN = 14             # RSI length in bars
RSI_BUY = 42.0           # RSI slice: buy when RSI falls below this
RSI_TP_BPS = 70          # RSI slice: take profit above its entry
RSI_SL_BPS = 30          # RSI slice: stop loss below its entry
MAX_SLIPPAGE_BPS = 100   # allowed move from the latest close to the fill

# Why $105, not $100: a buy must spend at least $100 and a sell must be
# worth at least $100 at the latest close, or the harness rejects it as
# below_min_notional. A $100 sell computed by truncating division lands a
# hair under $100 (v2 measured $99.99994) and is rejected, which then
# strands the slice's state with no cash to recover. $105 buys a 500 bp
# buffer over the minimum, so a one-bar adverse move to the fill cannot
# push a slice trade under it either.


class ScalpBot:
    """Keeps indicator state and decides the orders for each batch."""

    def __init__(self, state):
        self.state = state
        sym = state.hello["symbols"][0]
        self.symbol = sym["symbol"]
        self.qty_scale = sym["qty_scale"]
        self.price_scale = sym["price_scale"]
        self.quote_scale = state.hello["capital"]["quote_scale"]
        self.min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        self.slice_units = SLICE_USD * 10 ** self.quote_scale
        self.closes = []          # float closes, oldest first
        self.avg_gain = None      # Wilder RSI averages
        self.avg_loss = None
        self.prev_close = None
        self.core_in = False
        self.core_first = True    # the very first core entry needs no signal
        self.peak_price = 0.0
        # A slice is a $105 unit of the single position, designated for
        # short-term trading. active=True means the unit is held (as part
        # of the core) with a known entry price; False means it is sold
        # and waiting to be bought back. The units are designated (active)
        # when the core is bought, so their first action is a sell --
        # that is what frees the cash their later buy-backs use.
        self.mom_active = False   # momentum slice currently held
        self.mom_px = 0.0         # its entry price (decision bar's close)
        self.rsi_active = False   # RSI slice currently held
        self.rsi_px = 0.0         # its entry price
        self.pending = {}         # client_id -> (kind, side) of orders sent
        # but not yet answered, so a rejection can be undone: the slice
        # flags are optimistic, and a rejected order must not strand them.

    # -- indicators ------------------------------------------------------
    def _update_indicators(self, close):
        self.closes.append(close)
        if len(self.closes) > 64:
            del self.closes[: len(self.closes) - 64]
        if self.prev_close is not None:
            change = close - self.prev_close
            gain = change if change > 0 else 0.0
            loss = -change if change < 0 else 0.0
            if self.avg_gain is None:
                self.avg_gain = gain
                self.avg_loss = loss
            else:
                a = 1.0 / RSI_LEN
                self.avg_gain = gain * a + self.avg_gain * (1.0 - a)
                self.avg_loss = loss * a + self.avg_loss * (1.0 - a)
        self.prev_close = close

    def _rsi(self):
        if self.avg_gain is None or self.avg_loss is None:
            return 50.0
        if self.avg_loss == 0.0:
            return 100.0 if self.avg_gain > 0.0 else 50.0
        rs = self.avg_gain / self.avg_loss
        return 100.0 - 100.0 / (1.0 + rs)

    def _mom5_bps(self):
        if len(self.closes) < 6:
            return 0.0
        return (self.closes[-1] / self.closes[-6] - 1.0) * 10000.0

    def _qty_for_usd(self, usd_units, price):
        """How much qty (at qty_scale) a USD amount (in quote units) buys
        at this price (at price_scale). Ceiling, so the qty is worth at
        least the amount at this price -- a truncated qty lands under the
        $100 minimum and is rejected (see SLICE_USD)."""
        num = usd_units * 10 ** (self.qty_scale + self.price_scale)
        den = int(price) * 10 ** self.quote_scale
        return -(-num // den)

    def _send(self, state, kind, side, **fields):
        """Build one order with a fresh client_id and remember it, so the
        fill that answers it on the next batch can undo the optimistic
        state change if the harness rejected it. kind is core/mom/rsi."""
        cid = state.client_id()
        order = {
            "side": side,
            "symbol": self.symbol,
            "client_id": cid,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }
        order.update(fields)
        self.pending[cid] = (kind, side)
        return order

    def _reconcile_fills(self, batch):
        """Undo the optimistic slice/core flags for any order the harness
        rejected on the previous batch. A fill that landed needs nothing:
        the flags were already set to match it."""
        for fill in batch.get("fills", []):
            cid = fill.get("client_id")
            if cid not in self.pending:
                continue
            kind, side = self.pending.pop(cid)
            if fill.get("status") != "rejected":
                continue
            if kind == "core" and side == "buy":
                self.core_in = False
                self.mom_active = False
                self.rsi_active = False
            elif kind == "core" and side == "sell":
                self.core_in = True
            elif kind == "mom" and side == "sell":
                self.mom_active = True    # still held: the sale never happened
            elif kind == "mom" and side == "buy":
                self.mom_active = False   # still out: the buy never happened
            elif kind == "rsi" and side == "sell":
                self.rsi_active = True
            elif kind == "rsi" and side == "buy":
                self.rsi_active = False

    # -- decisions -------------------------------------------------------
    def on_batch(self, state, batch):
        close = state.close(self.symbol)
        if close is None:
            return []  # no bar for our symbol this minute: decide nothing
        close = float(close)
        self._update_indicators(close)
        self._reconcile_fills(batch)  # undo flags for rejected orders first

        # Reconcile with the real account: if the position is gone (sold,
        # flattened, or a buy was rejected) drop our internal position.
        holding = state.positions.get(self.symbol)
        has_position = holding is not None and holding.qty > 0
        if self.core_in and not has_position:
            self.core_in = False
            self.mom_active = False
            self.rsi_active = False
            self.peak_price = 0.0

        if state.warming_up:
            return []  # warm-up bars build history only; orders are rejected

        if len(self.closes) < MIN_HISTORY:
            return []  # not enough history for a signal yet

        orders = []
        rsi = self._rsi()
        mom5 = self._mom5_bps()
        position_value = state.value(self.symbol, holding.qty) if has_position else 0

        # --- core: buy once, hold, exit only on the wide trailing stop --
        if not self.core_in:
            reenter = self.core_first or mom5 > MOM_ENTRY_BPS
            if reenter and state.cash >= self.min_notional:
                room = state.weight_room(self.symbol)
                notional = state.cash if state.cash < room else room
                if notional >= self.min_notional:
                    self.core_in = True
                    self.core_first = False
                    self.peak_price = close
                    # designate both slice units at the core entry price
                    self.mom_active = True
                    self.mom_px = close
                    self.rsi_active = True
                    self.rsi_px = close
                    orders.append(self._send(
                        state, "core", "buy",
                        notional_quote_units=int(notional),
                    ))
                    return orders  # one decision per batch keeps fills clean
            return orders

        if close > self.peak_price:
            self.peak_price = close
        if close < self.peak_price * (1.0 - TRAIL_BPS / 10000.0):
            # catastrophe guard: sell everything, reset the slices
            self.core_in = False
            self.mom_active = False
            self.rsi_active = False
            self.peak_price = 0.0
            return [self._send(state, "core", "sell", qty=holding.qty)]

        # --- momentum slice: a $105 unit of the single position --------
        # active = the unit is held (designated at mom_px); a sell frees
        # its cash, and a later buy signal buys it back.
        if self.mom_active:
            take = self.mom_px * (1.0 + MOM_TP_BPS / 10000.0)
            stop = self.mom_px * (1.0 - MOM_SL_BPS / 10000.0)
            if mom5 < MOM_EXIT_BPS or close >= take or close <= stop:
                qty = self._qty_for_usd(self.slice_units, close)
                if 0 < qty < holding.qty and position_value > 2 * self.slice_units:
                    self.mom_active = False
                    orders.append(self._send(
                        state, "mom", "sell", qty=qty,
                    ))
        elif mom5 > MOM_ENTRY_BPS and state.cash >= self.slice_units:
            self.mom_active = True
            self.mom_px = close
            orders.append(self._send(
                state, "mom", "buy",
                notional_quote_units=int(self.slice_units),
            ))

        # --- RSI slice: a second $105 unit, mean-reversion -------------
        if self.rsi_active:
            take = self.rsi_px * (1.0 + RSI_TP_BPS / 10000.0)
            stop = self.rsi_px * (1.0 - RSI_SL_BPS / 10000.0)
            if close >= take or close <= stop:
                qty = self._qty_for_usd(self.slice_units, close)
                if 0 < qty < holding.qty and position_value > 2 * self.slice_units:
                    self.rsi_active = False
                    orders.append(self._send(
                        state, "rsi", "sell", qty=qty,
                    ))
        elif rsi < RSI_BUY and state.cash >= self.slice_units:
            self.rsi_active = True
            self.rsi_px = close
            orders.append(self._send(
                state, "rsi", "buy",
                notional_quote_units=int(self.slice_units),
            ))

        return orders


def on_hello(state):
    state.bot = ScalpBot(state)


def on_batch(state, batch):
    return state.bot.on_batch(state, batch)


makefun_bars.run(on_batch, on_hello=on_hello)
