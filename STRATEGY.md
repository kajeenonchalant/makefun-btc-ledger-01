# Strategy

## What the bot is playing for

The score is the final BTC multiplied by one minus the worst drawdown along the
way. That formula punishes two things at once: finishing with less BTC, and
dipping on the way there. Cash (BTC itself) never dips, so every moment spent
holding an asset is a deliberate trade: expected rise in exchange for drawdown
risk and a 0.3% fee on the way in and out. The baseline that trades on every
candle's direction makes hundreds of trades and fees itself to death; the bot
here is built on the opposite instinct — trade rarely, only when an asset has
already proven it is rising, and leave quickly when the proof stops.

## Entries

For each of ETH, SOL and RAY the bot keeps the recent closes of that asset's
own candles. It buys when all of these hold:

- The asset's close is at least 3% above its close 8 candles (2 hours) ago —
  an established rise, not a one-candle flicker.
- Fewer than 2 positions are open (held, or a buy still waiting to fill), so
  exposure and cross-asset fill interactions stay bounded.
- The asset is not in cooldown from a recent sale (8 of its own candles).
- The step is not in the last stretch of the window (step ≤ 272 of 288): a
  fill needs a next candle and a gain needs time to exist.

A buy risks 60% of total holdings. Because orders fill at the next candle's
open, the signal is deliberately based on closes only: the bot never pretends
to know a price it has not been sent.

## Exits

A position is sold in full (100%) on the first of its own candles where any
rule fires:

- Trailing stop: the close falls to 98.8% of the highest close since entry.
- Hard stop: the close falls to 98.5% of the price the position filled at.
- Momentum exit: the close is below the close 8 candles earlier.
- Time stop: the position is 32 candles old and not above its fill price.

Exits are intentionally twitchy. With the score multiplying the final balance
by one minus the worst drawdown, a small realised loss is cheap and a slow
slide is expensive; the fee on an extra round trip (0.6% of the position) is
smaller than the drawdown a stubborn position can print.

## The eligibility fallback

An entry with no filled trade ranks below every entry that traded, whatever
it kept. If no signal has produced a fill by step 176 and nothing is held or
waiting, the bot buys 20% of holdings in whichever asset has the strongest
8-candle ratio, provided that ratio is at least 99.5% (the asset is barely
down at worst). The position is then managed by the same exits, so in a
falling window the fallback costs a small, bounded loss instead of the whole
entry's eligibility.

## State and determinism

The bot mirrors the replay's fills per asset: an order decided on an asset's
line is treated as filled at the open of that asset's next candle only when
that candle closes exactly one step later; a later close means the order was
rejected (no candle) and nothing changed. All decisions are pure functions of
the lines received — no randomness, no clock, no state outside the candle
stream — so the two grading runs agree line for line. Prices are handled as
exact integers; only the signal ratios use division, on integers, in a fixed
order.

## Practice window behaviour

On the kit's practice window (2026-12-01 to 2026-12-04) this scores about
1.023 BTC-equivalent: final BTC ≈ 1.038, worst drawdown ≈ 1.44%, 4 filled
trades — against 1.0 with no trades (ineligible) for holding, and ≈ 0.62 for
the kit's trade-every-candle momentum baseline. On a time-reversed copy of
the same window (a falling market) it keeps ≈ 0.996 with a 0.19% worst
drawdown, the fallback trade being the only exposure. The final window is
different data; the point of the design is that the loss side stays small
when there is nothing to win.
