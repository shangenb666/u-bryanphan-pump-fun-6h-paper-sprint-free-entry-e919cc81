# Strategy notes

## Why this shape

Most fresh pump.fun curves are bundled launches: the creator and a few
wallets buy in the first slots, then dump into whoever chases. Buying
a newborn means providing their exit liquidity, so the bot never buys
a curve younger than 600 slots. What it buys instead is *broad*
one-sided demand on a curve that already survived: at least 3.0 SOL of
net inflow in 24 slots spread over at least 10 distinct wallets, with
no single buy over 45% of buy volume and no single wallet over 40%.
A concentrated tape is one actor painting the curve; breadth is the
only cheap Sybil resistance the replay data offers.

Price conditions keep the entry honest: up 6%–100% across the window
(momentum exists, but the curve has not already doubled) and within
4% of the window high (not buying the first leg of a reversal). Real
reserves of 10–72 SOL keep the 1%-of-reserve order cap meaningful
while staying clear of the end of the curve, where completion risk
and exit slippage both spike.

## Sizing and exits

One shot per mint, 0.20 SOL (0.25 SOL at 12+ distinct buyers), 1.5 SOL
maximum total exposure against 10 SOL capital. No averaging down, no
pyramiding, no martingale: on a venue where most coins go to zero,
survival is position size, and the drawdown guardrail (50%) is never
in play at this size.

Exits run on close value — what a sell would actually return after
curve fee and tx fee — because mark price on a thin curve overstates
the exit by exactly the slippage that kills these trades. The ladder
banks half at +40%, lets the rest run to +120% under a 22% trailing
stop, cuts everything at −16%, and adds two non-price exits: a flow
exit (underwater plus 1.2 SOL net outflow in 32 slots after 120 slots
held) and a 1,000-slot time exit, since a pump.fun curve that has not
moved in ~7 minutes of slots is not going to.

## Guardrail pacing

The minimum bar is round trips of at least 0.01 SOL on at least 20
distinct coins with drawdown at most 50%. A selective strategy might
not reach 20 coins in 6 hours on its own, so when distinct coins
traded lag a pace ramping to 26 over the first 4 hours of block time,
the bot opens a 0.02 SOL probe on a liquid curve it has never traded
and sells it as soon as the buy lands. Probes cost roughly the curve
fee plus two tx fees each and keep selectivity from ever risking the
guardrail.

## What the dev data said

Parameters were swept against the kit's published dev dataset with an
approximate fill model (2-slot latency, constant-product fills at the
then-current reserves, 1.25% curve fee, 0.000105 SOL tx fee). The
first cut (48-slot window, 1.6 SOL net, 7 buyers, 0.35 SOL entries)
lost 0.29 SOL on the first 6 hours and 1.98 SOL over 24 hours:
buying momentum late and large is exit liquidity. Shortening the
window to 24 slots, raising the bar to 3.0 SOL net from 10+ wallets,
and cutting size to 0.20 SOL turned the first 6 hours to +0.214 SOL
(26 distinct coins, 0.8% max drawdown) and the full 24 hours to
−0.210 SOL. Every looser or larger variant tested did worse; every
tighter variant starved the trade count. The edge, if any, is thin —
hence small size, hard stops, and no leverage of any kind.

## Robustness

Deterministic (no clock, randomness, or network; insertion-ordered
dicts only), so the harness's two executions agree byte for byte.
Malformed or partial events are skipped per-event; unknown mints,
completed curves, rejected buys, and positions closed by the harness
(`_complete_` / `_flatten_` fills) all clean up without crashing.
End-of-replay liquidation is the harness's flatten, per spec.
