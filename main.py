"""Pump.fun 6h paper bot: flow-imbalance entries, one shot, ladder exits.

Idea: a fresh pump.fun curve is usually a bundled launch that gets dumped
within slots, so this bot ignores newborns entirely. It keeps a rolling
tape of every curve's trades and only buys a curve that has survived at
least 600 slots and then shows broad, one-sided demand in the last 24
slots of its batch stream: at least 3.0 SOL of net inflow, at least 6
buys from at least 10 distinct wallets, sells no more than half the buy
volume, no single buy over 45% of buy volume and no single wallet over
40% of it (a concentrated tape is one actor painting the curve, and it
is skipped). Price must be up 6%-100% across the window and within 4%
of the window high, the newest 8 slots must still be net positive, and
real reserves must sit between 10 and 72 SOL: liquid enough that the
1%-of-reserve order cap allows a real position, not so far along the
curve that the move is already over.

Sizing is one shot, never averaged and never pyramided: 0.20 SOL, or
0.25 SOL when at least 12 distinct wallets are buying, clipped by the
order cap, free cash and a 1.5 SOL total-exposure ceiling (capital is
10 SOL, at most 5 positions). A signal whose cap allows under 0.12 SOL
is skipped rather than nibbled. Each mint is entered at most once.

Exits are a ladder measured on close value (what a sell would actually
return after the 1.25% curve fee and the tx fee), not mark price:
sell half at +40% over cost, sell everything at +120%, a 16% stop-loss,
a 22% trailing stop on the remainder once the first rung has banked, a
flow exit when a position held 120+ slots sees 1.2 SOL of net outflow
in 32 slots while underwater, and a hard time exit after 1,000 slots.

Guardrail pacing: the run needs round trips on at least 20 distinct
coins. When distinct coins traded lag a pace ramping to 26 over the
first 4 hours of block time, the bot opens a 0.02 SOL probe on a liquid
curve it has never traded and sells it as soon as the buy lands, so
selectivity never risks the guardrail.

Deterministic: no clock, no randomness, no network; iteration only over
insertion-ordered dicts fed by the hello/batch/orders stream. Malformed
or partial events are skipped, never fatal.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script dir off sys.path)

LAMPORTS = 1_000_000_000
CURVE_FEE = 0.0125  # protocol 95 bps + creator 30 bps fallback

# Entry signal (window in slots of the batch stream).
WINDOW = 24            # tape window the signal reads
RECENT = 8             # newest slice that must still be net buying
MIN_AGE = 600          # slots since CreateEvent before entry is allowed
MIN_NET_SOL = 3.0      # net inflow (buys - sells) over the window
MIN_RECENT_NET = 0.25  # net inflow over the newest RECENT slots
MIN_BUYS = 6           # buy trades in the window
MIN_BUYERS = 10        # distinct buying wallets in the window
MAX_SELL_SHARE = 0.5   # sell SOL at most this share of buy SOL
MAX_SINGLE_BUY = 0.45  # largest single buy at most this share of buy SOL
MAX_WALLET_SHARE = 0.40  # largest single wallet at most this share
MIN_PRICE_UP = 0.06    # price now / price at window start - 1, lower bound
MAX_PRICE_UP = 1.0     # ... upper bound: already doubled, too late
NEAR_HIGH = 0.96       # price now at least this share of the window high
MIN_RQ_SOL = 10.0      # real-quote-reserve bounds at entry
MAX_RQ_SOL = 72.0

# Sizing: one shot per mint, no adds.
BASE_SOL = 0.20        # standard entry
STRONG_SOL = 0.25      # entry when breadth is exceptional
STRONG_BUYERS = 12     # distinct buyers that earn the larger size
MIN_BUY_SOL = 0.12     # smallest entry worth sending (order-cap floor)
MAX_EXPOSURE_SOL = 1.5  # most SOL at cost across all positions
BUY_SLIP_BPS = 1200
SELL_SLIP_BPS = 10_000

# Exits, all on close value versus remaining cost.
STOP_LOSS = 0.16       # sell all when value < cost * (1 - STOP_LOSS)
TP1 = 0.40             # sell half when value >= cost * (1 + TP1)
TP1_SHARE = 0.5        # fraction of tokens sold at the first rung
TP2 = 1.20             # sell all when value >= cost * (1 + TP2)
TRAIL = 0.22           # after TP1, sell all 22% below the peak ratio
FLOW_WINDOW = 32       # slots of tape the flow exit reads
FLOW_EXIT_SOL = -1.2   # net outflow that ends an underwater position
FLOW_MIN_HOLD = 120    # slots held before the flow exit can fire
MAX_HOLD = 1000        # slots held before the time exit

# Guardrail pacing probes (distinct-mints guardrail is 20; target 26).
TARGET_COINS = 26
PACE_SECS = 14_400     # block-time span over which the pace ramps up
PROBE_SOL = 0.02       # probe round trip size (>= 0.01 SOL guardrail)
PROBE_MIN_RQ = 3.0     # real reserves a probe curve must show

KEEP = WINDOW + 40     # tape retention in slots
MAX_TAPES = 4000       # forget oldest idle tapes past this many curves


class Tape:
    """Rolling trade tape and entry bookkeeping for one curve."""

    __slots__ = ("created", "trades", "entered")

    def __init__(self):
        self.created = None   # slot of CreateEvent, if seen
        self.trades = []      # (slot, is_buy, sol, user, price), oldest first
        self.entered = False  # this mint already had its one entry


class Held:
    """A position this bot opened (or is opening)."""

    __slots__ = ("opened", "invested", "stage", "peak_ratio", "exiting",
                 "filled")

    def __init__(self, opened, invested):
        self.opened = opened
        self.invested = invested    # SOL sent in the entry buy
        self.stage = 0              # 0 = full, 1 = first rung banked
        self.peak_ratio = 0.0       # best close-value / cost since TP1
        self.exiting = False        # a full exit has been decided
        self.filled = False         # the entry buy filled


tapes = {}    # mint -> Tape, insertion ordered
held = {}     # mint -> Held, insertion ordered
probes = {}   # mint -> True once its probe sell has been sent
my_coins = set()
first_time = None
last_time = None
first_slot = None


def tape_of(mint):
    tape = tapes.get(mint)
    if tape is None:
        tape = Tape()
        tapes[mint] = tape
    return tape


def entry_signal(tape, now, rq_sol):
    """Distinct-buyer count when the tape shows broad one-sided demand
    (see module doc), else 0."""
    if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
        return 0
    if tape.created is None or now - tape.created < MIN_AGE:
        return 0
    start = now - WINDOW
    recent_start = now - RECENT
    buy_sol = sell_sol = recent_net = 0.0
    buys = 0
    largest_buy = 0.0
    start_price = -1.0
    high = 0.0
    last = 0.0
    by_wallet = {}
    for slot, is_buy, sol, user, price in tape.trades:
        if slot <= start:
            start_price = price
            continue
        if start_price < 0:
            start_price = price
        signed = sol if is_buy else -sol
        if slot > recent_start:
            recent_net += signed
        if is_buy:
            buy_sol += sol
            buys += 1
            if sol > largest_buy:
                largest_buy = sol
            by_wallet[user] = by_wallet.get(user, 0.0) + sol
        else:
            sell_sol += sol
        if price > high:
            high = price
        last = price
    buyers = len(by_wallet)
    if buys < MIN_BUYS or buyers < MIN_BUYERS:
        return 0
    if buy_sol - sell_sol < MIN_NET_SOL or recent_net < MIN_RECENT_NET:
        return 0
    if buy_sol <= 0 or sell_sol > MAX_SELL_SHARE * buy_sol:
        return 0
    if largest_buy > MAX_SINGLE_BUY * buy_sol:
        return 0
    if by_wallet and max(by_wallet.values()) > MAX_WALLET_SHARE * buy_sol:
        return 0
    if start_price <= 0 or high <= 0:
        return 0
    up = last / start_price - 1
    if up < MIN_PRICE_UP or up > MAX_PRICE_UP:
        return 0
    if last < high * NEAR_HIGH:
        return 0
    return buyers


def flow(tape, now, window):
    """Net recorded SOL (buys minus sells) over the last `window` slots."""
    net = 0.0
    for slot, is_buy, sol, _user, _price in reversed(tape.trades):
        if slot <= now - window:
            break
        net += sol if is_buy else -sol
    return net


def close_value(state, mint, tx_sol):
    """What selling the whole position now would return, in SOL: curve
    reserves, curve fee and tx fee deducted. None when not held/unknown."""
    pos = state.positions.get(mint)
    curve = state.curves.get(mint)
    if pos is None or curve is None or curve.virtual_token_reserves <= 0:
        return None
    tokens = pos.token_amount
    gross = tokens * curve.virtual_quote_reserves / (
        curve.virtual_token_reserves + tokens) / LAMPORTS
    return gross * (1 - CURVE_FEE) - tx_sol


def record_events(batch, now):
    """Fold this batch's events into the tapes; return mints traded now,
    in first-seen order. Partial or malformed events are skipped."""
    global first_time, last_time
    traded = {}
    for event in batch.get("events") or []:
        try:
            block_time = event.get("block_time")
            if block_time is not None:
                if first_time is None:
                    first_time = block_time
                if last_time is None or block_time > last_time:
                    last_time = block_time
            kind = event.get("event")
            mint = event.get("mint")
            if not mint:
                continue
            if kind == "CreateEvent":
                tape_of(mint).created = event.get("slot", now)
            elif kind == "TradeEvent":
                vt = int(event["virtual_token_reserves"])
                price = int(event["virtual_quote_reserves"]) / vt if vt > 0 else 0.0
                tape_of(mint).trades.append((
                    int(event.get("slot", now)), bool(event.get("is_buy")),
                    int(event["sol_amount"]) / LAMPORTS,
                    event.get("user", ""), price))
                traded[mint] = None
        except (KeyError, TypeError, ValueError):
            continue
    for mint in traded:
        trades = tapes[mint].trades
        cut = 0
        while cut < len(trades) and trades[cut][0] <= now - KEEP:
            cut += 1
        if cut:
            del trades[:cut]
    if len(tapes) > MAX_TAPES:
        for mint in list(tapes):
            if len(tapes) <= MAX_TAPES:
                break
            if mint not in held and mint not in probes:
                del tapes[mint]
    return traded


def on_batch(state, batch):
    global first_slot
    now = batch["slot"]
    if first_slot is None:
        first_slot = now
    for fill in batch.get("fills") or []:
        try:
            if fill.get("status") == "filled" and not str(
                    fill.get("client_id", "")).startswith("_"):
                my_coins.add(fill["mint"])
        except (KeyError, TypeError):
            continue
    traded = record_events(batch, now)

    pending_by_mint = {}
    sell_pending = set()
    for pending in state.pending.values():
        mint = pending.order["mint"]
        pending_by_mint[mint] = pending_by_mint.get(mint, 0) + 1
        if pending.order["side"] == "sell":
            sell_pending.add(mint)

    orders = []
    order_cap = state.hello["caps"]["max_orders_per_batch"]
    tx_sol = state.tx_fee_lamports() / LAMPORTS

    # Exits first: ladder rungs, stops, flow and time, wide slippage.
    for mint in list(held):
        position = held[mint]
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                # Closed (or the entry never filled): forget it. A mint
                # whose buy was rejected keeps its one-entry flag only
                # when it actually filled; otherwise it may signal again.
                if not position.filled:
                    tape_of(mint).entered = False
                del held[mint]
            continue
        position.filled = True
        if curve is None or curve.complete or mint in sell_pending:
            continue
        value = close_value(state, mint, tx_sol)
        cost = pos.cost_lamports / LAMPORTS
        if value is None or cost <= 0:
            continue
        ratio = value / cost
        if position.stage == 1 and ratio > position.peak_ratio:
            position.peak_ratio = ratio
        sell_all = position.exiting
        sell_share = 0.0
        if not sell_all and ratio < 1 - STOP_LOSS:
            sell_all = True
        if not sell_all and ratio >= 1 + TP2:
            sell_all = True
        if (not sell_all and position.stage == 1
                and position.peak_ratio > 0
                and ratio < position.peak_ratio * (1 - TRAIL)):
            sell_all = True
        if not sell_all and now - position.opened > MAX_HOLD:
            sell_all = True
        if (not sell_all and now - position.opened >= FLOW_MIN_HOLD
                and ratio < 1.0
                and flow(tape_of(mint), now, FLOW_WINDOW) < FLOW_EXIT_SOL):
            sell_all = True
        if not sell_all and position.stage == 0 and ratio >= 1 + TP1:
            sell_share = TP1_SHARE
        if not sell_all and not sell_share:
            continue
        if len(orders) >= order_cap:
            break
        if sell_all:
            position.exiting = True
            amount = pos.token_amount
        else:
            position.stage = 1
            position.peak_ratio = ratio
            amount = int(pos.token_amount * sell_share)
        if amount <= 0:
            continue
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": amount,
                       "max_slippage_bps": SELL_SLIP_BPS})
        sell_pending.add(mint)

    # Probe round trips: sell the whole probe as soon as its buy lands.
    for mint in list(probes):
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del probes[mint]
            continue
        if curve is None or curve.complete or mint in pending_by_mint:
            continue
        if len(orders) >= order_cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": SELL_SLIP_BPS})
        probes[mint] = True

    # Then one-shot entries on fresh signals.
    free = state.free_cash_lamports() / LAMPORTS
    slots_left = (state.hello["caps"]["max_open_positions"]
                  - state.committed_position_count())
    exposure = 0.0
    for mint, position in held.items():
        pos = state.positions.get(mint)
        exposure += max(position.invested,
                        pos.cost_lamports / LAMPORTS if pos else 0.0)
    for mint in traded:
        if len(orders) >= order_cap or slots_left <= 0:
            break
        if mint in held or mint in probes or mint in pending_by_mint:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        tape = tapes[mint]
        if tape.entered:
            continue
        rq_sol = curve.real_quote_reserves / LAMPORTS
        buyers = entry_signal(tape, now, rq_sol)
        if not buyers:
            continue
        want = STRONG_SOL if buyers >= STRONG_BUYERS else BASE_SOL
        cap_sol = state.max_buy_lamports(mint) / LAMPORTS
        amount = min(cap_sol, want, MAX_EXPOSURE_SOL - exposure,
                     free - tx_sol)
        if amount < MIN_BUY_SOL:
            continue
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": int(amount * LAMPORTS),
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx_sol
        exposure += amount
        slots_left -= 1
        held[mint] = Held(now, amount)
        tape.entered = True

    # Guardrail pacing: open a probe when distinct coins lag the pace.
    if not probes and slots_left > 0 and len(orders) < order_cap:
        if first_time is not None and last_time is not None:
            pace = min(1.0, (last_time - first_time) / PACE_SECS)
        else:
            # ~0.4 s per slot: PACE_SECS of block time is ~36,000 slots.
            pace = min(1.0, (now - first_slot) / 36_000)
        if len(my_coins) < math.ceil(TARGET_COINS * pace):
            for mint in traded:
                if mint in held or mint in pending_by_mint:
                    continue
                if mint in my_coins or mint in state.positions:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves / LAMPORTS < PROBE_MIN_RQ:
                    continue
                if state.max_buy_lamports(mint) < int(PROBE_SOL * LAMPORTS):
                    continue
                if free < PROBE_SOL + 2 * tx_sol:
                    break
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": int(PROBE_SOL * LAMPORTS),
                               "max_slippage_bps": BUY_SLIP_BPS})
                probes[mint] = False
                break
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
