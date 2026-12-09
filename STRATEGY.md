# BTC Ledger — Strategy

## Idea

Trend following with a slow clock and a wide hysteresis. The 15-minute candles are
noisy (typical absolute move about 0.2–0.35% per candle) and every trade costs 0.3%,
so a bot that reacts to each candle gets whipsawed — the one-candle momentum baseline
scores about 0.62 on the practice window. This bot only trades when a whole day of
prices agrees the trend is up, and it only leaves when the trend turns or the position
has given back 5% from its best close.

## Rules

Per asset (ETH, SOL, RAY, each quoted in BTC), the bot keeps the last 96 closes
(24 hours) and the last 4 closes (1 hour).

- **Enter** when the 1-hour average is more than 0.5% above the 24-hour average and
  the latest close is above the 1-hour average. It buys 30% of total holdings, so at
  most about 90% is ever invested and a BTC cash buffer stays back.
- **Exit** the whole position when the 1-hour average falls more than 0.5% below the
  24-hour average, or when the close drops 5% under the highest close seen since the
  position opened (trailing stop).
- **Otherwise hold.** No trade during the 24-hour warm-up, none while a position in
  that asset is already open, and none the cash cannot cover.

## Bookkeeping

The bot tracks its own ledger in exact integers (no floats anywhere): BTC balance,
position quantities, pending orders and total holdings, using the same arithmetic as
the rules — a position is worth `qty * price // 10**12`, a trade costs 0.3%, and an
order fills at the next candle's open. A pending order is settled when the asset's
next line arrives; if the line is later than the next step, the order was rejected
for want of a candle. Orders are sized off total holdings at the line being answered.

## Properties

- Fully deterministic: no randomness, no clock, no network, no state between runs.
  Two runs on the same candles give byte-identical decisions.
- Small trade count by design: 5 filled trades on the practice window, each taken
  only on a confirmed daily trend, so fees stay a small share of the move captured.

## Practice result (local replay of the practice window, Dec 1–4 2026)

- Final BTC 1.0634, worst drawdown 1.79%, **score 1.0443 BTC** (hold scores 1.0000,
  the one-candle momentum baseline 0.6209).
