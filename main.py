"""Paper-trading bot for the pump.fun 6-hour replay (agent-fun/replay/v2).

Strategy, after grading a first momentum design locally and watching it churn
itself to death on fees: snipe fresh launches, small and fast, with a rug
filter. Every coin is watched from its CreateEvent. In its first few slots
the bot reads the opening tape -- how much the creator bought, how many other
wallets piled in (a launch bundled by many wallets in its first slot is
usually a cluster waiting to dump), whether the creator has already sold, and
how much real SOL the curve holds. It buys only launches that pass, for a
small stake (further capped by the harness at 1% of real reserves), takes
profit fast, cuts losers, never holds past a short slot limit, and leaves at
once if the creator sells. Many small independent flips: no single coin can
hurt much, and the winners only need to outrun fees plus the stopped losers.

The competition bar needs a round trip of at least 0.01 SOL on at least 20
coins; the sniper normally clears that many times over, and small probe
round trips are paced as a fallback if launches are scarce.

Deterministic: no clock, no randomness, no environment reads; iteration is
over insertion-ordered dicts fed by the batch stream. Paper money only.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = 1_000_000_000
CURVE_FEE = 0.0125  # protocol + creator fee on a curve trade, approx.

# --- launch filter ----------------------------------------------------------
MIN_AGE = 2             # youngest age for a first buy
MAX_AGE = 3             # oldest age (slots since create) for a first buy
MIN_RQ_SOL = 1.0        # real SOL reserve window at decision time
MAX_RQ_SOL = 30.0
MIN_DEV_BUY_SOL = 0.2   # creator's own buys before entry, window
MAX_DEV_BUY_SOL = 1.0
MIN_BUYERS = 0          # distinct non-creator buyers before entry, window
MAX_BUYERS = 0          # more than this in the first slots = bundled cluster
MIN_TRADES = 0
MAX_SELL_RATIO = 1.0    # SOL sold by others / SOL bought, at most
MIN_RUNUP = 0.0         # price now over create price, window (as a multiple)
MAX_RUNUP = 100.0

# --- sizing and exits --------------------------------------------------------
STAKE_SOL = 0.10        # aim per coin (the 1%-of-reserve cap usually binds first)
MIN_BUY_SOL = 0.005     # smallest buy worth paying the tx fee for
TAKE_PROFIT = 0.15      # sell when close value is this far over cost
STOP_LOSS = 0.12        # sell when close value is this far under cost
TRAIL_ARM = 0.0         # trailing stop arms at this gain (0 = off)
TRAIL = 0.10            # ... and exits on this fall from peak value
MAX_HOLD = 10           # slots held at most
BUY_SLIP_BPS = 500
EXIT_DEV_SELL = 1       # leave at once when the creator sells (0 = hold through)
ADD_MAX = 0             # pyramiding adds per position (0 = off)
ADD_STAKE_SOL = 0.10    # aim per add (1%-of-reserve cap usually binds)
ADD_DELAY = 2           # slots between adds
ADD_WINDOW = 30         # adds only within this many slots of entry
ADD_MIN_UP = 0.03       # add only while price is at least this far over entry
ADD_MIN_RQ_SOL = 2.0    # ... and the reserve has grown to at least this
MAX_TOTAL_SOL = 0.60    # most SOL into one coin, entry plus adds

# --- guardrail probes --------------------------------------------------------
TARGET_COINS = 26       # distinct coins to round-trip (bar is 20)
PACE_SLOTS = 40000      # reach the target pace over roughly the first 5 hours
PROBE_SOL = 0.015
PROBE_MIN_RQ = 3.0


class Launch:
    __slots__ = ("created", "creator", "create_price", "dev_buy", "dev_sold",
                 "buyers", "trades", "buy_sol", "sell_sol", "decided")

    def __init__(self, created, creator, create_price):
        self.created = created
        self.creator = creator
        self.create_price = create_price
        self.dev_buy = 0.0
        self.dev_sold = False
        self.buyers = set()
        self.trades = 0
        self.buy_sol = 0.0
        self.sell_sol = 0.0
        self.decided = False


class Held:
    __slots__ = ("opened", "creator", "peak", "exiting", "dev_sold",
                 "invested", "entry_price", "last_add", "adds")

    def __init__(self, opened, creator, invested=0.0, entry_price=0.0):
        self.opened = opened
        self.creator = creator
        self.peak = 0.0
        self.exiting = False
        self.dev_sold = False
        self.invested = invested
        self.entry_price = entry_price
        self.last_add = opened
        self.adds = 0


launches = {}
held = {}
probes = set()
my_coins = set()
first_slot = None


def passes(lch, rq_sol, price):
    if lch.dev_sold:
        return False
    if not MIN_RQ_SOL <= rq_sol <= MAX_RQ_SOL:
        return False
    if not MIN_DEV_BUY_SOL <= lch.dev_buy <= MAX_DEV_BUY_SOL:
        return False
    if not MIN_BUYERS <= len(lch.buyers) <= MAX_BUYERS:
        return False
    if lch.trades < MIN_TRADES:
        return False
    if lch.buy_sol > 0 and lch.sell_sol / lch.buy_sol > MAX_SELL_RATIO:
        return False
    if lch.create_price > 0 and price > 0:
        runup = price / lch.create_price
        if not MIN_RUNUP <= runup <= MAX_RUNUP:
            return False
    return True


def on_batch(state, batch):
    global first_slot
    now = batch["slot"]
    if first_slot is None:
        first_slot = now
    fresh = []
    for f in batch["fills"]:
        if f["status"] == "filled" and not f["client_id"].startswith("_"):
            my_coins.add(f["mint"])
    for e in batch["events"]:
        kind = e["event"]
        mint = e["mint"]
        if kind == "CreateEvent":
            vt = int(e["virtual_token_reserves"])
            price = int(e["virtual_quote_reserves"]) / vt if vt else 0.0
            launches[mint] = Launch(e["slot"], e.get("creator") or e.get("user"), price)
            fresh.append(mint)
        elif kind == "TradeEvent":
            sol = int(e["sol_amount"]) / SOL
            lch = launches.get(mint)
            if lch is not None and not lch.decided:
                lch.trades += 1
                if e["is_buy"]:
                    lch.buy_sol += sol
                    if e["user"] == lch.creator:
                        lch.dev_buy += sol
                    else:
                        lch.buyers.add(e["user"])
                else:
                    lch.sell_sol += sol
                    if e["user"] == lch.creator:
                        lch.dev_sold = True
                if mint not in fresh:
                    fresh.append(mint)
            h = held.get(mint)
            if h is not None and not e["is_buy"] and e["user"] == h.creator:
                h.dev_sold = True

    marks = {m["mint"]: m for m in batch["marks"]}
    pending = {}
    for po in state.pending.values():
        pending.setdefault(po.order["mint"], []).append(po.order["side"])
    orders = []
    order_cap = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports() / SOL

    # --- exits first ---------------------------------------------------------
    for mint in list(held):
        h = held[mint]
        pos = state.positions.get(mint)
        if pos is None:
            if mint not in pending:
                del held[mint]
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        mk = marks.get(mint)
        vq = int(mk["virtual_quote_reserves"]) if mk else curve.virtual_quote_reserves
        vt = int(mk["virtual_token_reserves"]) if mk else curve.virtual_token_reserves
        tokens = pos.token_amount
        value = (tokens * vq / (vt + tokens) / SOL) * (1 - CURVE_FEE) - tx if vt else 0.0
        cost = pos.cost_lamports / SOL
        h.peak = max(h.peak, value)
        leave = h.exiting or (h.dev_sold and EXIT_DEV_SELL)
        if not leave and cost > 0 and value >= cost * (1 + TAKE_PROFIT):
            leave = True
        if not leave and cost > 0 and value <= cost * (1 - STOP_LOSS):
            leave = True
        if (not leave and TRAIL_ARM > 0 and cost > 0
                and h.peak >= cost * (1 + TRAIL_ARM) and value < h.peak * (1 - TRAIL)):
            leave = True
        if not leave and now - h.opened >= MAX_HOLD:
            leave = True
        if not leave:
            continue
        h.exiting = True
        if "sell" in pending.get(mint, ()):
            continue
        if len(orders) >= order_cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": tokens, "max_slippage_bps": 10000})

    # --- probe exits -----------------------------------------------------------
    for mint in list(probes):
        pos = state.positions.get(mint)
        if pos is None:
            if mint not in pending:
                probes.discard(mint)
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete or mint in pending:
            continue
        if len(orders) >= order_cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount, "max_slippage_bps": 10000})

    # --- snipe fresh launches that pass the filter ------------------------------
    free = state.free_cash_lamports() / SOL
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    for mint in fresh:
        if len(orders) >= order_cap:
            break
        lch = launches.get(mint)
        if lch is None or lch.decided:
            continue
        if now - lch.created < MIN_AGE:
            continue
        if now - lch.created > MAX_AGE:
            lch.decided = True
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            lch.decided = True
            continue
        rq = curve.real_quote_reserves / SOL
        price = curve.virtual_quote_reserves / curve.virtual_token_reserves \
            if curve.virtual_token_reserves else 0.0
        if not passes(lch, rq, price):
            # Too many bundled buyers or a creator sell never un-happens; a
            # reserve still below the window may grow within the age limit.
            if lch.dev_sold or len(lch.buyers) > MAX_BUYERS or rq > MAX_RQ_SOL:
                lch.decided = True
            continue
        if slots_left <= 0 or mint in pending or mint in held:
            continue
        amount = min(state.max_buy_lamports(mint) / SOL, STAKE_SOL, free - tx)
        if amount < MIN_BUY_SOL:
            continue
        lch.decided = True
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": int(amount * SOL),
                       "max_slippage_bps": BUY_SLIP_BPS})
        held[mint] = Held(now, lch.creator, amount, price)
        free -= amount + tx
        slots_left -= 1

    # --- pyramid into strength: add while price holds over entry ---------------
    for mint, h in list(held.items()):
        if len(orders) >= order_cap:
            break
        if h.exiting or h.dev_sold or h.adds >= ADD_MAX:
            continue
        if now - h.opened > ADD_WINDOW or now - h.last_add < ADD_DELAY:
            continue
        if mint in pending or mint not in state.positions:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if curve.real_quote_reserves / SOL < ADD_MIN_RQ_SOL:
            continue
        price = curve.virtual_quote_reserves / curve.virtual_token_reserves \
            if curve.virtual_token_reserves else 0.0
        if h.entry_price <= 0 or price < h.entry_price * (1 + ADD_MIN_UP):
            continue
        amount = min(state.max_buy_lamports(mint) / SOL, ADD_STAKE_SOL,
                     MAX_TOTAL_SOL - h.invested, free - tx)
        if amount < MIN_BUY_SOL:
            continue
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": int(amount * SOL),
                       "max_slippage_bps": BUY_SLIP_BPS})
        h.invested += amount
        h.adds += 1
        h.last_add = now
        free -= amount + tx

    # Drop launch records that can no longer be entered.
    if len(launches) > 4000:
        for mint in [m for m, l in launches.items() if now - l.created > MAX_AGE + 5]:
            del launches[mint]

    # --- guardrail probe pacing ---------------------------------------------------
    if not probes and slots_left > 0 and len(orders) < order_cap:
        pace = min(1.0, (now - first_slot) / PACE_SLOTS)
        if len(my_coins) < TARGET_COINS * pace:
            for e in batch["events"]:
                if e["event"] != "TradeEvent":
                    continue
                mint = e["mint"]
                if mint in held or mint in probes or mint in pending:
                    continue
                if mint in my_coins or mint in state.positions:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves / SOL < PROBE_MIN_RQ:
                    continue
                if free < PROBE_SOL + 2 * tx:
                    break
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": int(PROBE_SOL * SOL),
                               "max_slippage_bps": BUY_SLIP_BPS})
                probes.add(mint)
                break
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
