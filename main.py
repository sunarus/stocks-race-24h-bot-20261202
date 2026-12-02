"""Zeronom Stocks Racer — Donchian breakout + pyramiding bot.

make.fun competition stocks-race-24h-20261202-0400: four tokenized stocks
(NVDAX, QQQX, SPYX, TSLAX), 1-minute bars, $1,000 USDC start, long only.
Orders decided on the bars closing at minute t fill at the open of the
next bar. Dev-gate backtest (parent, close-based, 15 bps/fill): +$14.42,
38 trades, max drawdown 1.1%.

Strategy, per asset, independently:
  * Entry: flat and close >= the highest close of the previous 30 bars
    -> buy 25% of equity.
  * Pyramid: in, one tranche, and close >= entry * 1.01 -> buy another
    25% of equity (a position may never exceed 50% of equity).
  * Exit half: close <= peak * 0.99 -> sell half the held qty (or the
    whole position if half is below the $1 minimum).
  * Exit rest: half sold and (close <= peak * 0.97 or close < EMA50)
    -> sell all remaining qty.
EMA50 is a classic EMA (k = 2/51) seeded with the first close.

All thresholds are named constants below. No clock, no randomness, no
network, no files outside the repo: two runs produce byte-identical
action logs. Orders are answered in the fixed order NVDAX, QQQX, SPYX,
TSLAX, at most one per asset per batch.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- universe and history ---
SYMBOLS = ("NVDAX", "QQQX", "SPYX", "TSLAX")
HISTORY_LEN = 200  # closes kept per asset (the channel needs 31, EMA50 needs history)

# --- strategy constants (every threshold lives here, nothing magic below) ---
DONCHIAN_N = 30        # breakout channel: the previous N closes, not the current bar
TRANCHE_DEN = 4        # each tranche buys 1/4 of current equity
PYRAMID_BPS = 100      # pyramid once close is +100 bps above the entry reference
PYRAMID_ATTEMPTS = 3   # try on the bar the condition first holds, and the next 2 bars
TRAIL_HALF_BPS = 100   # exit half at -100 bps from the peak close
TRAIL_FULL_BPS = 300   # exit rest at -300 bps from the peak close
EMA_PERIOD = 50        # EMA50, k = 2 / (50 + 1)
EMA_K = 2.0 / (EMA_PERIOD + 1)
MAX_SLIPPAGE_BPS = 100  # every order names this
MIN_NOTIONAL = 1_000_000  # $1 in quote units (1 USDC = 1,000,000 units)
BPS = 10_000           # basis points per unit


class _Asset:
    """Per-asset state: price history plus the open position's bookkeeping."""

    __slots__ = (
        "closes", "ema", "entry", "peak", "tranches",
        "half_sold", "pyramid_tries", "pending_entry",
    )

    def __init__(self):
        self.closes = []       # closes, oldest first, capped at HISTORY_LEN
        self.ema = None        # EMA50, seeded with the first close
        self.entry = 0         # entry reference: the close on the entry bar
        self.peak = 0          # highest close since entry
        self.tranches = 0      # 0 flat, 1 one tranche, 2 pyramided
        self.half_sold = False
        self.pyramid_tries = 0  # attempts used since the pyramid condition first held
        self.pending_entry = False  # entry order placed last batch, fill not yet seen

    def reset(self):
        """Forget the position (history and EMA survive: a re-entry reuses them)."""
        self.entry = 0
        self.peak = 0
        self.tranches = 0
        self.half_sold = False
        self.pyramid_tries = 0
        self.pending_entry = False


ASSETS = {sym: _Asset() for sym in SYMBOLS}


def _buy(sym, notional):
    return {
        "side": "buy",
        "symbol": sym,
        "notional_quote_units": notional,
        "max_slippage_bps": MAX_SLIPPAGE_BPS,
    }


def _sell(sym, qty):
    return {
        "side": "sell",
        "symbol": sym,
        "qty": qty,
        "max_slippage_bps": MAX_SLIPPAGE_BPS,
    }


def _update_history(batch):
    """Fold this batch's bars into per-asset close history + EMA50.

    Returns the set of symbols that had a bar in this batch (a symbol
    with no bar here keeps a stale close and is not traded on it).
    """
    seen = set()
    for bar in batch.get("bars", []):
        sym = bar.get("symbol")
        if sym not in ASSETS:
            continue
        close = int(bar["c"])
        a = ASSETS[sym]
        a.closes.append(close)
        if len(a.closes) > HISTORY_LEN:
            del a.closes[:-HISTORY_LEN]
        if a.ema is None:
            a.ema = float(close)
        else:
            a.ema = close * EMA_K + a.ema * (1.0 - EMA_K)
        seen.add(sym)
    return seen


def on_batch(state, batch):
    seen = _update_history(batch)
    if state.warming_up:
        # Warm-up bars build history only; every order here is rejected.
        return []
    orders = []
    cash_left = state.cash  # buys in this reply share it; sells never fund buys
    equity = state.equity
    for sym in SYMBOLS:
        if sym not in seen:
            continue
        a = ASSETS[sym]
        close = state.close(sym)
        if close is None:
            continue
        pos = state.positions.get(sym)
        held = pos.qty if pos is not None else 0

        # --- reconcile local state with the account ---
        if a.pending_entry:
            if held > 0:
                a.pending_entry = False
                if a.tranches == 0:
                    a.entry = close
                    a.peak = close
                    a.tranches = 1
                    a.half_sold = False
            else:
                # The entry order never filled: reset so we can try again.
                a.reset()
        elif held == 0:
            if a.tranches > 0:
                # Position gone (flattened or rejected) with no order pending.
                a.reset()
        elif a.tranches == 0:
            # A position is held but we have no local state: adopt it.
            a.entry = close
            a.peak = close
            a.tranches = 1
            a.half_sold = False

        # --- signals: at most one order per asset per batch ---
        if held == 0:
            # Flat: Donchian breakout entry (30-bar high, not the current bar).
            if a.tranches == 0 and len(a.closes) > DONCHIAN_N:
                prev_high = max(a.closes[-DONCHIAN_N - 1:-1])
                if close >= prev_high:
                    notional = min(
                        equity // TRANCHE_DEN,
                        state.weight_room(sym),
                        cash_left,
                    )
                    if notional >= MIN_NOTIONAL and cash_left >= MIN_NOTIONAL:
                        orders.append(_buy(sym, notional))
                        cash_left -= notional
                        a.entry = close
                        a.peak = close
                        a.tranches = 1
                        a.half_sold = False
                        a.pyramid_tries = 0
                        a.pending_entry = True
            continue

        # In a position: track the peak, then exits, then the pyramid.
        if close > a.peak:
            a.peak = close
        if not a.half_sold and close * BPS <= a.peak * (BPS - TRAIL_HALF_BPS):
            # Exit half: half the held qty, at least 1 unit; if half is
            # below the $1 minimum, sell the whole position instead.
            half = held // 2
            if half < 1:
                half = 1
            if half >= held or state.value(sym, half) < MIN_NOTIONAL:
                orders.append(_sell(sym, held))
                a.reset()
            else:
                orders.append(_sell(sym, half))
                a.half_sold = True
        elif a.half_sold and (
            close * BPS <= a.peak * (BPS - TRAIL_FULL_BPS)
            or (a.ema is not None and close < a.ema)
        ):
            # Exit rest: half sold and price 300 bps off the peak, or the
            # close fell below EMA50. Sell everything that is left.
            orders.append(_sell(sym, held))
            a.reset()
        elif a.tranches == 1:
            # Pyramid: one tranche in, close 100 bps above the entry
            # reference. At most 3 attempts (the bar it first holds, +2).
            # A half-exited position may pyramid back in on a second leg
            # up (matches the backtested design); the exit-rest rule
            # below still governs the final exit while half_sold is set.
            if close * BPS >= a.entry * (BPS + PYRAMID_BPS):
                if a.pyramid_tries < PYRAMID_ATTEMPTS:
                    a.pyramid_tries += 1
                    notional = min(
                        equity // TRANCHE_DEN,
                        state.weight_room(sym),
                        cash_left,
                    )
                    if notional >= MIN_NOTIONAL and cash_left >= MIN_NOTIONAL:
                        orders.append(_buy(sym, notional))
                        cash_left -= notional
                        a.tranches = 2
                        a.pyramid_tries = 0
            else:
                a.pyramid_tries = 0
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
