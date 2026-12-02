[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/sunarus/stocks-race-24h-bot-20261202/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/sunarus/stocks-race-24h-bot-20261202/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

Built for the [make.fun stocks race 24h bounty](https://make.fun/bounty/stocks-race-24h-20261202-0400).

# Zeronom Stocks Racer

A trading bot for the make.fun competition
`stocks-race-24h-20261202-0400`: four tokenized stocks (NVDAX, QQQX, SPYX,
TSLAX), 1-minute bars, $1,000 USDC start, long only. The bot is
`main.py` (Python 3.13, standard library only, plus the vendored
`agent-fun/bars-replay/v1` shim in `vendor/makefun_bars.py`).

## Strategy

Donchian breakout with pyramiding, per asset, independently:

- **Entry:** flat and the close breaks above the highest close of the
  previous 30 bars → buy 25% of equity.
- **Pyramid:** one tranche in and the close is 100 bps above the entry
  reference → buy another 25% of equity (a position never exceeds 50%
  of equity; at most 3 attempts).
- **Exit half:** the close falls 100 bps below the peak close since
  entry → sell half the held qty (or the whole position if half is
  below the $1 minimum).
- **Exit rest:** half sold and the close is 300 bps below the peak, or
  the close falls below EMA50 → sell everything that is left.

EMA50 is a classic EMA (k = 2/51) seeded with the first close. All
thresholds are named constants at the top of `main.py`. No clock, no
randomness, no network: two runs produce byte-identical action logs.
Dev-gate backtest (close-based, 15 bps/fill): **+$14.42, 38 trades,
max drawdown 1.1%** — above the $0 net-PnL dev gate.

## Grade locally

From the kit directory (worktree first, then committed):

```sh
node cli/makefun.mjs grade-local --kit <kit> --bot . --driver process --worktree
```

Then commit and grade the committed head the same way without
`--worktree`.
