# BTC Ledger bot: selective trend-following with drawdown discipline, in Python 3.13 with the standard library only.
#
# The protocol (agent-fun/btc-ledger/v1), one JSON object per line each way, nothing else on either stream:
#   - In: one closed 15-minute candle per line, quoted in BTC:
#       {"asset":"ETH","t":<close, ms since the epoch>,"open":"…","high":"…","low":"…","close":"…","volume":"0"}
#     Prices are decimal integer strings in pBTC (10^-12 BTC) per whole unit; volume is always "0". Each step sends
#     one line per asset in the order ETH, SOL, RAY; an asset with no recorded candle at a step gets no line.
#   - Out: exactly one decision per input line, for that line's asset, written and flushed before the next line:
#       {"action":"hold"}  |  {"action":"buy","pct":N}  |  {"action":"sell","pct":N}   (N a whole number 20 to 100)
#     Any other answer counts as a hold. Nothing comes after the last line: stdin ends and the bot exits.
#
# The score is the final BTC times one minus the worst drawdown, so this bot is built to lose as little as possible
# first and to gain second: it stays in BTC (a flat equity curve, no drawdown) unless an asset has already risen
# clearly, it risks a fixed share of holdings on at most two positions at once, and it leaves a position quickly
# when the rise stops. A late fallback trade keeps the entry eligible (at least one filled trade) in a window
# where no asset ever qualifies. See STRATEGY.md for the full reasoning.
#
# The bot mirrors the replay's fills per asset: an order decided on an asset's line fills at the open of that
# asset's next candle, which is the next line for that asset only when it closes exactly one step later; a later
# close means the order was rejected (no candle) and nothing changed. Prices are compared as exact integers or
# as ratios of integers; no float ever decides a fill, only the signal ratios, which are deterministic.

import json
import sys

STEP_MS = 15 * 60_000

# Signal parameters (see STRATEGY.md): a strong, already-established rise over the lookback, a moderate share of
# holdings per position, and exits that react within a few candles.
LOOKBACK = 8            # candles in the entry momentum window (2 hours)
ENTRY_NUM = 103         # enter when close / close[-LOOKBACK] >= ENTRY_NUM / ENTRY_DEN (a 3% rise)
ENTRY_DEN = 100
BUY_PCT = 100            # share of total holdings risked on one position
MAX_POSITIONS = 2       # positions (held or awaiting a buy fill) at once
TRAIL_NUM = 985         # trailing stop: sell when the close falls to 98.5% of the peak close since entry
HARD_NUM = 985          # hard stop: sell when the close falls to 98.5% of the fill price
STOP_DEN = 1000
EXIT_FAST = 8           # momentum exit: sell when the close is below the close EXIT_FAST candles ago
TIME_STOP = 32          # sell a position this old (in its own candles) when it is not above its fill price
COOLDOWN = 8            # candles to sit out an asset after selling it
LAST_ENTRY_STEP = 256   # no fresh entries this close to the end (a fill needs a next candle, gains need time)
FALLBACK_STEP = 176     # from here, if nothing has filled yet, take one small trade on the least weak asset
FALLBACK_LAST = 280
FALLBACK_PCT = 20
FALLBACK_NUM = 995      # the fallback asset's lookback ratio must be at least 99.5% (barely down at worst)
HISTORY = 48            # closes kept per asset; every window above reads well inside it

HOLD = {"action": "hold"}


class Asset:
    """One asset's view: its recent closes, whether a position is held (after fills), and the order still waiting."""

    __slots__ = ("closes", "held", "pending", "peak", "fill_price", "age", "cool")

    def __init__(self):
        self.closes = []
        self.held = False
        self.pending = None      # None or (side, t of the line the order was decided on)
        self.peak = 0            # highest close since the position filled
        self.fill_price = 0      # the open the position filled at
        self.age = 0             # candles seen while holding
        self.cool = 0            # candles of cooldown left after a sale


class Bot:
    def __init__(self):
        self.assets = {}
        self.step = -1           # index of the step the current line belongs to (distinct closes seen, minus one)
        self.last_t = None
        self.filled = 0          # filled orders of our own, buys and sells (the closing sale is not ours to count)

    def view(self, name):
        v = self.assets.get(name)
        if v is None:
            v = self.assets[name] = Asset()
        return v

    def resolve(self, v, t, open_, close):
        """Apply the fill (or the rejection) of the order waiting on this asset, now its next candle has arrived."""
        p = v.pending
        if p is None:
            return
        v.pending = None
        if t != p[1] + STEP_MS:
            return  # no candle at the next step: the replay rejected the order, nothing changed
        self.filled += 1
        if p[0] == "buy":
            v.held = True
            v.peak = close
            v.fill_price = open_
            v.age = 0
        else:
            v.held = False

    def decide(self, line):
        """The decision for one candle line, per STRATEGY.md. A line that cannot be read is answered hold."""
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset, t, open_, close = c.get("asset"), c.get("t"), c.get("open"), c.get("close")
        if not isinstance(asset, str) or type(t) is not int:
            return HOLD
        if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
                and isinstance(close, str) and close.isascii() and close.isdigit()):
            return HOLD
        if len(open_) > 20 or len(close) > 20:
            return HOLD
        if t != self.last_t:
            self.step += 1
            self.last_t = t
        v = self.view(asset)
        o, k = int(open_), int(close)
        self.resolve(v, t, o, k)
        v.closes.append(k)
        if len(v.closes) > HISTORY:
            del v.closes[0]
        if v.held:
            v.age += 1
            if k > v.peak:
                v.peak = k
        if v.cool > 0:
            v.cool -= 1
        if v.held:
            return self.exit_decision(v, t, k)
        return self.entry_decision(asset, v, t, k)

    def exit_decision(self, v, t, k):
        """Sell everything when any exit rule fires: trailing stop, hard stop, momentum down, or a stale position."""
        n = len(v.closes)
        if k * STOP_DEN <= v.peak * TRAIL_NUM:
            return self.sell(v, t)
        if k * STOP_DEN <= v.fill_price * HARD_NUM:
            return self.sell(v, t)
        if n > EXIT_FAST and v.closes[-1] < v.closes[-1 - EXIT_FAST]:
            return self.sell(v, t)
        if v.age >= TIME_STOP and k <= v.fill_price:
            return self.sell(v, t)
        return HOLD

    def sell(self, v, t):
        v.pending = ("sell", t)
        v.cool = COOLDOWN
        return {"action": "sell", "pct": 100}

    def open_positions(self):
        """Positions held or awaiting a buy fill, across every asset: the exposure the entry rules cap."""
        n = 0
        for v in self.assets.values():
            if v.held or (v.pending is not None and v.pending[0] == "buy"):
                n += 1
        return n

    def entry_decision(self, name, v, t, k):
        """Buy when this asset has already risen clearly over the lookback; late in the window, if nothing has
        filled yet, buy a small share of the least weak asset instead, so the entry keeps its one filled trade."""
        n = len(v.closes)
        if v.cool == 0 and n > LOOKBACK and self.step <= LAST_ENTRY_STEP:
            if self.open_positions() < MAX_POSITIONS:
                if k * ENTRY_DEN >= v.closes[-1 - LOOKBACK] * ENTRY_NUM:
                    v.pending = ("buy", t)
                    return {"action": "buy", "pct": BUY_PCT}
                return HOLD
        if (self.filled == 0 and not any(x.held for x in self.assets.values())
                and not any(x.pending is not None and x.pending[0] == "buy" for x in self.assets.values())
                and FALLBACK_STEP <= self.step <= FALLBACK_LAST and n > LOOKBACK):
            # The fallback fires only on the strongest asset's own line: compare every asset's lookback ratio.
            best_name, best_num, best_den = None, 0, 1
            for name, x in self.assets.items():
                if len(x.closes) > LOOKBACK:
                    num, den = x.closes[-1], x.closes[-1 - LOOKBACK]
                    if num * best_den > best_num * den:
                        best_name, best_num, best_den = name, num, den
            if best_name == name and best_num * 1000 >= best_den * FALLBACK_NUM:
                v.pending = ("buy", t)
                return {"action": "buy", "pct": FALLBACK_PCT}
        return HOLD


def main():
    """Answer every line on stdin (split on "\n" alone; an empty one too, with a hold) with one decision line on
    stdout, flushed at once, until end of input, then exit."""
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
