# u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81
[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81) [![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/shangenb666/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81) [![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/shangenb666/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)

A deterministic paper-trading bot for make.fun's `pumpfun-replay/v2`
harness: 10 SOL of paper capital, at most 5 open positions, orders
capped at 1% of a curve's real reserves, scored on net PnL over a
6-hour pump.fun replay. Flow-imbalance entries, one shot per coin,
ladder exits. See `STRATEGY.md` for the reasoning.

## Strategy, with exact parameters

Entry — all of these must hold on the batch where the coin trades:

- Curve age at least 600 slots since its `CreateEvent`; newborns are
  never bought.
- Real quote reserves between 10 and 72 SOL.
- Last 24 slots: net inflow (buys − sells) at least 3.0 SOL, at least
  6 buys from at least 10 distinct wallets, sell volume at most 50% of
  buy volume, largest single buy at most 45% of buy volume, largest
  single wallet at most 40% of buy volume.
- Newest 8 slots still net positive by at least 0.25 SOL.
- Price up 6%–100% across the 24-slot window and within 4% of the
  window high (no chasing a curve that already doubled).

Sizing — one shot, never averaged, never pyramided:

- 0.20 SOL per entry, 0.25 SOL when at least 12 distinct wallets are
  buying; clipped by the 1%-of-reserve order cap, free cash, and a
  1.5 SOL total-exposure ceiling. Signals whose cap allows under
  0.12 SOL are skipped. Each mint is entered at most once.
- Buy slippage limit 1200 bps.

Exits — measured on close value (curve reserves minus the 1.25% curve
fee and the tx fee), not mark price; sell slippage limit 10000 bps:

- Take-profit ladder: sell 50% of tokens at +40% over cost, sell
  everything at +120%.
- Stop-loss: sell everything below −16% versus cost.
- Trailing stop: after the first rung banks, sell everything 22%
  below the peak close-value/cost ratio.
- Flow exit: held at least 120 slots, underwater, and 1.2 SOL of net
  outflow in the last 32 slots.
- Time exit: everything out after 1,000 slots held.

Guardrail pacing: the run needs round trips of at least 0.01 SOL on at
least 20 distinct coins. When distinct coins traded lag a pace ramping
to 26 over the first 4 hours of block time, the bot opens a 0.02 SOL
probe on a liquid curve (real reserves at least 3 SOL) it has never
traded and sells it as soon as the buy lands.

The bot is deterministic — no clock, no randomness, no network — and
skips malformed or partial events instead of crashing. Positions left
at the end of the replay are flattened by the harness.

## Run it

The grader runs it as `python3 -P -s main.py` speaking
`agent-fun/replay/v2` (hello / batch / orders JSON lines) on
stdin/stdout. Locally:

```sh
PYTHONHASHSEED=0 python3 -P -s main.py < replay.ndjson
```

`vendor/makefun_bot.py` is the kit's Python shim, copied unchanged;
`main.py` is the strategy. Python 3.13, standard library only.

## Local check

Replayed against the kit's published dev dataset with an approximate
fill model (orders fill 2 slots after decision at the then-current
curve reserves, 1.25% curve fee, 0.000105 SOL tx fee): first 6 hours
+0.214 SOL net, 31 buys / 35 sells, 26 distinct coins, 0.8% max
drawdown. The full 24-hour dev window gives −0.210 SOL — the edge is
thin and window-dependent, so sizing stays small on purpose.
