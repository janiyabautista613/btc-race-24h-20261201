# BTC 24h Race — dip-swing + breakout bot

[![make.fun · btc-race-24h-20261201-1800](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/competitions/btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/janiyabautista613/btc-race-24h-20261201/rank.svg)](https://make.fun/competitions/btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/janiyabautista613/btc-race-24h-20261201/reward.svg)](https://make.fun/competitions/btc-race-24h-20261201-1800)

Entry for the [make.fun](https://make.fun/competitions/btc-race-24h-20261201-1800) bounty
**Race a BTC trading bot live for 24 hours** — $100, 50 places paid. A trading bot
for Coinbase Wrapped BTC (cbBTC) on 1-minute bars, simulation only with
$1,000 of paper USDC. It must make money on the frozen 24-hour dev window
to race, make at least 1 trade, and keep max drawdown under 25% on the
24-hour live race.

## How it works

`main.py` (Python 3.13, standard library only, deterministic, no network,
no clock) speaks `agent-fun/bars-replay/v1` through the vendored SDK shim
in `vendor/` and trades one symbol, CBBTC, long only:

- **Core — sliced big-dip swing.** Buys when the close dips 140 bps below
  the rolling 240-bar high **and** the bar closes up (a bounce off the
  dip, not a falling knife), taking 85% of equity in $150 slices (one per
  bar), and exits at +300 bps, at −200 bps, or when the close falls 100 bps
  below the highest close since entry (trailing stop), sliced back out
  $150 per bar. This rides the window's big dip and recovery — the only
  move large enough to beat the ~26 bps full-size round-trip cost. The
  bounce filter is what keeps it out of waterfalls, and the trailing stop
  locks in a recovery instead of giving it back.
- **Trend — small breakout slice.** Buys on a breakout to a new 120-bar
  high, 30% of equity in $200 slices, exits at +150 or −100 bps, or on the
  same 100 bps trailing stop. Catches the multi-hour trends a 24h window
  holds; sits out when the market goes nowhere. Core and trend never hold
  at once (one open position).
- **No clock trades.** The 24h race needs only 1 trade, so every order is
  earned by a signal.

## Backtest (frozen 24h dev window, exact replay of the kit's fill model)

| metric | value |
| --- | --- |
| net PnL | **+$28.64** |
| trades | 32 |
| max drawdown | 1.1% |
| rejected orders | 0 |

Robustness: +$4.83 on the Nov 30 02:00 dev window, −$10.18 on the choppy
Dec 1 02:00 window; block-bootstrap resamples of the dev window (12
windows): mean net PnL **+$63.55**, 12 of 12 in profit, worst +$3.65.
Two runs on the same data produce byte-identical replies, and the bot
runs cleanly as user `nobody` with `python3 -P -s`.

## Run it

The grader runs `python3 -P -s /bot/main.py` with `PYTHONHASHSEED=0`.
Locally, grade it the way the server does:

```
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process
```

## Files

- `main.py` — the bot (the whole strategy).
- `vendor/makefun_bars.py` — byte-identical copy of the kit's Python SDK shim.
- `LICENSE` — MIT.

Built for the make.fun bounty
[btc-race-24h-20261201-1800](https://make.fun/competitions/btc-race-24h-20261201-1800).
