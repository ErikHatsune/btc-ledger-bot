"""BTC Ledger trading bot for make.fun's "BTC Ledger: Trade 3 Assets, Keep the Most BTC" bounty.

Reads one BTC-quoted 15-minute candle per line on stdin (JSON, keys asset/t/open/high/low/
close/volume) and answers each line with exactly one decision before the next line arrives:
{"action":"hold"} or {"action":"buy","pct":N} or {"action":"sell","pct":N}.

Strategy (my own design, tuned on the practice window with a local replay):
  Trend following with a slow clock and a wide hysteresis, so the 0.3% fee per trade and
  the 15-minute noise cannot whipsaw it. Per asset, keep the last 96 closes (24 hours)
  and the last 4 closes (1 hour). Enter when the 1-hour average sits more than 0.5%
  above the 24-hour average and the latest close is above the 1-hour average; exit the
  whole position when the 1-hour average falls more than 0.5% below the 24-hour average,
  or when the close drops 5% under the highest close seen since the position opened
  (trailing stop). Each entry risks 30% of total holdings, so at most about 90% is ever
  invested and a cash buffer of BTC stays back. No trade is taken during the 24-hour
  warm-up, while a position is already open, or when the cash cannot cover the spend.

The bot keeps its own exact-integer ledger (same arithmetic as the rules: value(q, p)
= q*p//10**12, fee 0.3%, fills at the next candle's open) so it knows its BTC balance,
its positions, its pending orders and its total holdings at every line, and sizes each
order off that. Everything is deterministic: no randomness, no clock, no network, no
state between runs. Prices are compared as Python integers, never floats.
"""

import json
import sys
from collections import deque

STEP_MS = 15 * 60_000
PBTC = 10 ** 12
START_PBTC = PBTC

FAST_N = 4          # 1-hour average
SLOW_N = 96         # 24-hour average
EPS_NUM = 1005      # 0.5% hysteresis: fast > slow * 1005/1000 to enter, < slow * 995/1000 to exit
EPS_DEN = 1000
BUY_PCT = 30        # percent of total holdings per entry
STOP_NUM = 95       # trailing stop: sell when close < peak * 95/100
STOP_DEN = 100

HOLD = {"action": "hold"}


def value(qty, price):
    return (qty * price) // PBTC


def after_fee(amount):
    return (amount * 9970) // 10000


class AssetState:
    """One asset's price history, position and pending order."""

    __slots__ = ("closes", "fast_sum", "slow_sum", "qty", "peak", "pending")

    def __init__(self):
        self.closes = deque(maxlen=SLOW_N)
        self.fast_sum = 0
        self.slow_sum = 0
        self.qty = 0
        self.peak = 0
        # pending: None or (side, amount, t) — amount is spend (buy) or quantity (sell).
        self.pending = None

    def add_close(self, close):
        if len(self.closes) == SLOW_N:
            self.slow_sum -= self.closes[0]
        if len(self.closes) >= FAST_N:
            self.fast_sum -= self.closes[-FAST_N]
        self.closes.append(close)
        self.slow_sum += close
        self.fast_sum += close

    def ready(self):
        return len(self.closes) >= SLOW_N

    def fast_avg_gt_slow(self, num, den):
        """fast_avg * num > slow_avg * den, exact integers."""
        return self.fast_sum * SLOW_N * num > self.slow_sum * FAST_N * den

    def close_gt_fast(self, close):
        return close * FAST_N > self.fast_sum


class Bot:
    def __init__(self):
        self.btc = START_PBTC
        self.latest = {}
        self.assets = {}

    def asset(self, name):
        st = self.assets.get(name)
        if st is None:
            st = AssetState()
            self.assets[name] = st
        return st

    def equity(self):
        e = self.btc
        for name, st in self.assets.items():
            if st.qty > 0:
                e += value(st.qty, self.latest[name])
        return e

    def waiting_buys(self):
        return sum(st.pending[1] for st in self.assets.values()
                   if st.pending is not None and st.pending[0] == "buy")

    def apply_fill(self, name, line):
        """Settle this asset's pending order, if any, at this line's open."""
        st = self.assets[name]
        p = st.pending
        if p is None:
            return
        side, amount, t = p
        st.pending = None
        if line["t"] != t + STEP_MS:
            return  # no candle at the next step: the order was rejected
        open_ = int(line["open"])
        if side == "buy":
            qty = (after_fee(amount) * PBTC) // open_
            if qty == 0:
                return  # rejected at the fill, takes no BTC
            self.btc -= amount
            st.qty += qty
        else:
            gross = value(amount, open_)
            self.btc += after_fee(gross)
            st.qty -= amount

    def decide(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset = c.get("asset")
        t = c.get("t")
        open_ = c.get("open")
        close = c.get("close")
        if not isinstance(asset, str) or type(t) is not int:
            return HOLD
        if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
                and isinstance(close, str) and close.isascii() and close.isdigit()):
            return HOLD
        if len(open_) > 20 or len(close) > 20:
            return HOLD
        st = self.asset(asset)
        self.apply_fill(asset, c)
        close_i = int(close)
        self.latest[asset] = close_i
        st.add_close(close_i)
        if not st.ready():
            return HOLD
        # Track the peak close while a position is held, for the trailing stop.
        if st.qty > 0 and close_i > st.peak:
            st.peak = close_i
        if st.qty > 0:
            # Exit: trend turned (fast average under slow by 0.5%), or trailing stop hit.
            if (not st.fast_avg_gt_slow(EPS_DEN, EPS_DEN - (EPS_NUM - EPS_DEN))
                    or close_i * STOP_DEN < st.peak * STOP_NUM):
                st.peak = 0
                st.pending = ("sell", st.qty, t)
                return {"action": "sell", "pct": 100}
            return HOLD
        # Enter: uptrend confirmed (fast average 0.5% above slow), close above the fast
        # average, cash covers the spend.
        if st.fast_avg_gt_slow(EPS_DEN, EPS_NUM) and st.close_gt_fast(close_i):
            spend = (self.equity() * BUY_PCT) // 100
            if spend > self.btc - self.waiting_buys():
                return HOLD
            st.peak = close_i
            st.pending = ("buy", spend, t)
            return {"action": "buy", "pct": BUY_PCT}
        return HOLD


def main():
    """Answer every line on stdin with one decision line on stdout, flushed at once,
    until end of input."""
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
