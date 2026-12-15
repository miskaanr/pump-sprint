"""Pump.fun 6H paper sprint bot: survivor pyramid and dip harvest.

Paper money only, agent-fun/replay/v2. The bot answers every batch with
orders decided from that batch and earlier ones: hello caps bound the
open positions and the orders per batch, each order resolves two slots
after the slot that decided it, and nothing here reads a clock, the
network, or an unseeded random source, so two executions of the same
replay produce the same orders byte for byte.

Two entry families share one risk shell. Momentum: a mature curve
with accelerating net inflow, many distinct buyers, little selling, and
price holding near its window high gets a small first buy, then capped
pyramid tranches only while it keeps proving itself. Dip: a curve that ran,
fell hard from its peak, and is being bought again is harvested for
the bounce. Every family exits on a stop, a trailing stop from its
best liquidation value, a take-profit, a flow reversal, or a time
limit -- on these curves the median winner gives its gains back, so
the exits are deliberately tight. Small guardrail probes on liquid,
orderly curves keep the round-trip count on pace for the 20-coin
minimum bar without risking real size.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL
WINDOW_SEC = 90           # tape window every signal reads

# --- momentum entry ---------------------------------------------------------
MIN_AGE_SEC = 300         # younger curves are mostly bundled launches
MAX_AGE_SEC = 21600
MIN_REAL_SOL = 2 * SOL
MAX_REAL_SOL = 20 * SOL   # past this the easy multiple is gone
MIN_NET_FLOW = 3 * SOL // 2
MIN_BUYS = 8
MIN_BUYERS = 6
MAX_SELL_SHARE = 0.15     # sell SOL / buy SOL inside the window
MIN_PRICE_UP = 0.22
MAX_PRICE_UP = 2.60
NEAR_HIGH = 0.90
MAX_BUYER_SHARE = 0.50

# --- dip harvest --------------------------------------------------------------
DIP_ON = 1
DIP_MIN_REAL = 8 * SOL
DIP_MAX_REAL = 40 * SOL
DIP_FROM_PEAK = 0.62      # price / all-time tape peak at most
DIP_WINDOW_DROP = -0.05   # bounce confirmed: window change at least this
DIP_MIN_NET = 0
DIP_MIN_BUYS = 4
DIP_MIN_BUYERS = 4
DIP_FIRST_BUY = 10 * SOL // 100

# --- sizing -------------------------------------------------------------------
FIRST_BUY = 20 * SOL // 100
ADD_BUY = 20 * SOL // 100
MAX_POSITION_COST = 150 * SOL // 100
MAX_ADDS = 7
ADD_GAP_SEC = 45
ADD_MIN_GAIN = 1.05
MIN_BUY = 2 * SOL // 100  # above the 0.01 SOL round-trip bar
BUY_SLIPPAGE_BPS = 3000
SELL_SLIPPAGE_BPS = 10000  # exits must land
REENTRY_ON = 1
REENTRY_GAP_SEC = 600
MAX_CAMPAIGNS = 3

# --- exits per family: stop, trail arm, trail ratio, take-profit, max hold ---
EXITS = {
    "momentum": (0.90, 1.10, 0.92, 1.35, 450),
    "dip": (0.85, 1.20, 0.85, 2.00, 900),
    "probe": (0.92, 1.08, 0.94, 1.25, 300),
}
REVERSAL_NET = -SOL
REVERSAL_FROM_PEAK = 0.82

# --- guardrail probes -----------------------------------------------------------
PROBE_BUY = 2 * SOL // 100
PROBE_MIN_REAL = 3 * SOL
PROBE_MAX_REAL = 25 * SOL
TARGET_COINS = 22         # pace target, above the 20-coin bar
PACE_FULL_SEC = 5 * 3600  # reach it inside a 6h window
MAX_PROBES_OPEN = 3

EQUITY_FLOOR = 65 * SOL // 10  # stop opening real size below 6.5 SOL


class Tape:
    """One curve's recent recorded trades and the facts entry needs."""

    __slots__ = ("created_ts", "creator", "trades", "creator_sold",
                 "peak_price", "last_price", "complete")

    def __init__(self, ts, creator):
        self.created_ts = ts
        self.creator = creator
        self.trades = deque()  # (ts, is_buy, quote_lamports, user, price)
        self.creator_sold = 0
        self.peak_price = 0.0
        self.last_price = 0.0
        self.complete = False


class Held:
    """Bot-side bookkeeping for one open or pending position."""

    __slots__ = ("kind", "opened_ts", "adds", "last_add_ts", "peak_value",
                 "exit_sent", "buy_sent_ts", "saw_position")

    def __init__(self, kind, ts):
        self.kind = kind
        self.opened_ts = ts
        self.adds = 0
        self.last_add_ts = ts
        self.peak_value = 0
        self.exit_sent = False
        self.buy_sent_ts = ts
        self.saw_position = False


def price_of(event):
    vt = int(event["virtual_token_reserves"])
    if vt <= 0:
        return 0.0
    return int(event["virtual_quote_reserves"]) / vt


def liquidation(state, mint):
    """What selling the whole position now would roughly pay, fees off."""
    holding = state.positions.get(mint)
    curve = state.curves.get(mint)
    if holding is None or curve is None or curve.virtual_token_reserves <= 0:
        return 0
    tokens = holding.token_amount
    gross = tokens * curve.virtual_quote_reserves // (
        curve.virtual_token_reserves + tokens)
    if gross > curve.real_quote_reserves:
        gross = curve.real_quote_reserves
    fees = gross * 125 // 10000  # 95 + 30 bps curve fees
    return gross - fees - state.tx_fee_lamports()


class Strategy:
    def __init__(self):
        self.tapes = {}
        self.held = {}          # mint -> Held, insertion ordered
        self.campaigns = {}     # mint -> campaigns started
        self.last_exit_ts = {}
        self.round_trips = 0
        self.bought_mints = set()  # distinct coins with a buy sent
        self.first_ts = None
        self.now_ts = 0

    # -- tape and fill upkeep --------------------------------------------------
    def observe(self, state, batch):
        touched = []
        for fill in batch["fills"]:
            mint = fill["mint"]
            held = self.held.get(mint)
            if held is None:
                continue
            if fill["side"] == "buy" and fill["status"] != "filled" \
                    and not held.saw_position:
                # The opening buy never landed: free the mint again.
                del self.held[mint]
                self.campaigns[mint] = self.campaigns.get(mint, 1) - 1
            elif fill["side"] == "sell" and fill["status"] != "filled":
                held.exit_sent = False  # retry the exit next batch
        for event in batch["events"]:
            ts = int(event.get("timestamp") or event.get("block_time") or 0)
            if ts:
                if self.first_ts is None:
                    self.first_ts = ts
                self.now_ts = max(self.now_ts, ts)
            mint = event["mint"]
            kind = event["event"]
            if kind == "CreateEvent":
                self.tapes[mint] = Tape(ts, event.get("creator")
                                        or event.get("user"))
                continue
            tape = self.tapes.get(mint)
            if tape is None:
                tape = self.tapes[mint] = Tape(ts, event.get("creator"))
            if kind == "CompleteEvent":
                tape.complete = True
                continue
            price = price_of(event)
            quote = int(event["quote_amount"])
            tape.trades.append((ts, bool(event["is_buy"]), quote,
                                event["user"], price))
            tape.last_price = price
            if price > tape.peak_price:
                tape.peak_price = price
            if not event["is_buy"] and event["user"] == tape.creator:
                tape.creator_sold += quote
            cutoff = ts - WINDOW_SEC
            while tape.trades and tape.trades[0][0] < cutoff:
                tape.trades.popleft()
            touched.append(mint)
        for mint in list(self.held):
            held = self.held[mint]
            if mint in state.positions:
                held.saw_position = True
                continue
            if not held.saw_position:
                continue
            if any(p.order["mint"] == mint for p in state.pending.values()):
                continue
            del self.held[mint]
            self.round_trips += 1
            self.last_exit_ts[mint] = self.now_ts
        return touched

    # -- signals -----------------------------------------------------------------
    def window_stats(self, tape):
        buy_sol = sell_sol = buys = 0
        buyers = {}
        first_price = None
        high = 0.0
        for ts, is_buy, quote, user, price in tape.trades:
            if first_price is None:
                first_price = price
            if price > high:
                high = price
            if is_buy:
                buys += 1
                buy_sol += quote
                buyers[user] = buyers.get(user, 0) + quote
            else:
                sell_sol += quote
        return buy_sol, sell_sol, buys, buyers, first_price, high

    def classify(self, state, mint):
        """The entry family this curve qualifies for now, or None."""
        tape = self.tapes.get(mint)
        curve = state.curves.get(mint)
        if tape is None or curve is None or tape.complete or curve.complete:
            return None
        if self.campaigns.get(mint, 0) >= MAX_CAMPAIGNS:
            return None
        if not REENTRY_ON and self.campaigns.get(mint, 0) >= 1:
            return None
        if self.now_ts - self.last_exit_ts.get(mint, -10 ** 9) \
                < REENTRY_GAP_SEC and mint in self.last_exit_ts:
            return None
        age = self.now_ts - tape.created_ts
        real = curve.real_quote_reserves
        buy_sol, sell_sol, buys, buyers, first_price, high = \
            self.window_stats(tape)
        if not first_price or high <= 0 or buy_sol <= 0:
            return None
        net = buy_sol - sell_sol
        up = tape.last_price / first_price - 1.0
        near = tape.last_price / high
        if MIN_AGE_SEC <= age <= MAX_AGE_SEC \
                and MIN_REAL_SOL <= real <= MAX_REAL_SOL \
                and tape.creator_sold <= SOL // 10 \
                and net >= MIN_NET_FLOW and buys >= MIN_BUYS \
                and len(buyers) >= MIN_BUYERS \
                and sell_sol <= MAX_SELL_SHARE * buy_sol \
                and max(buyers.values()) <= MAX_BUYER_SHARE * buy_sol \
                and MIN_PRICE_UP <= up <= MAX_PRICE_UP and near >= NEAR_HIGH:
            return "momentum"
        if DIP_ON and DIP_MIN_REAL <= real <= DIP_MAX_REAL \
                and age >= MIN_AGE_SEC and tape.peak_price > 0 \
                and tape.last_price <= DIP_FROM_PEAK * tape.peak_price \
                and up >= DIP_WINDOW_DROP and net >= DIP_MIN_NET \
                and near >= 0.95 \
                and buys >= DIP_MIN_BUYS and len(buyers) >= DIP_MIN_BUYERS \
                and buy_sol >= sell_sol:
            return "dip"
        return None

    def probe_ok(self, state, mint, desperate=False):
        tape = self.tapes.get(mint)
        curve = state.curves.get(mint)
        if tape is None or curve is None or tape.complete or curve.complete:
            return False
        if self.campaigns.get(mint, 0) >= 1 and not desperate:
            return False
        real = curve.real_quote_reserves
        if real < (2 * SOL if desperate else PROBE_MIN_REAL) \
                or real > PROBE_MAX_REAL:
            return False
        if self.now_ts - tape.created_ts < (60 if desperate else 120):
            return False
        buy_sol, sell_sol, buys, buyers, first_price, high = \
            self.window_stats(tape)
        if not first_price or high <= 0:
            return False
        if desperate:
            return (buys >= 3 and buy_sol >= sell_sol
                    and tape.last_price >= 0.85 * high)
        return (buys >= 5 and len(buyers) >= 4
                and buy_sol - sell_sol >= 3 * SOL // 10
                and sell_sol <= 0.5 * buy_sol
                and tape.last_price >= 0.92 * high
                and tape.last_price >= 0.95 * first_price)

    def pace_target(self):
        if self.first_ts is None:
            return 0
        elapsed = max(0, self.now_ts - self.first_ts)
        return min(TARGET_COINS, TARGET_COINS * elapsed // PACE_FULL_SEC)

    def equity(self, state):
        total = state.cash
        for mint in state.positions:
            value = liquidation(state, mint)
            if value > 0:
                total += value
        return total

    # -- main callback -------------------------------------------------------------
    def on_batch(self, state, batch):
        touched = self.observe(state, batch)
        caps = state.hello["caps"]
        orders = []
        order_cap = caps["max_orders_per_batch"]
        free = state.free_cash_lamports()
        tx = state.tx_fee_lamports()

        def send(order):
            nonlocal free
            if len(orders) >= order_cap:
                return False
            orders.append(order)
            free -= tx
            if order["side"] == "buy":
                free -= order["quote_lamports"]
            return True

        # 1. Exits first: a slot freed here is a slot a runner can take.
        for mint, held in list(self.held.items()):
            holding = state.positions.get(mint)
            if holding is None or held.exit_sent:
                continue
            value = liquidation(state, mint)
            if value > held.peak_value:
                held.peak_value = value
            cost = holding.cost_lamports
            if cost <= 0:
                continue
            stop, arm, trail, take, max_hold = EXITS[held.kind]
            ratio = value / cost
            age = self.now_ts - held.opened_ts
            reason = (ratio <= stop or ratio >= take or age >= max_hold
                      or (held.peak_value >= arm * cost
                          and value <= trail * held.peak_value))
            if not reason and held.kind != "probe":
                tape = self.tapes.get(mint)
                if tape is not None:
                    buy_sol, sell_sol, _, _, _, _ = self.window_stats(tape)
                    if buy_sol - sell_sol <= REVERSAL_NET \
                            and held.peak_value > 0 \
                            and value <= REVERSAL_FROM_PEAK * held.peak_value:
                        reason = True
            if reason and send({"side": "sell", "mint": mint,
                                "token_amount": holding.token_amount,
                                "max_slippage_bps": SELL_SLIPPAGE_BPS}):
                held.exit_sent = True

        slots = caps["max_open_positions"] - state.committed_position_count()

        # 2. Pyramid into proven momentum strength.
        for mint, held in list(self.held.items()):
            if held.kind != "momentum" or held.exit_sent \
                    or held.adds >= MAX_ADDS:
                continue
            holding = state.positions.get(mint)
            if holding is None or holding.cost_lamports >= MAX_POSITION_COST:
                continue
            if self.now_ts - held.last_add_ts < ADD_GAP_SEC:
                continue
            if any(p.order["mint"] == mint for p in state.pending.values()):
                continue
            if liquidation(state, mint) < ADD_MIN_GAIN * holding.cost_lamports:
                continue
            tape = self.tapes.get(mint)
            if tape is None or tape.complete:
                continue
            buy_sol, sell_sol, buys, _, _, high = self.window_stats(tape)
            if buy_sol - sell_sol <= 0 or buys < 3 or high <= 0 \
                    or tape.last_price < 0.92 * high:
                continue
            amount = min(state.max_buy_lamports(mint), ADD_BUY,
                         MAX_POSITION_COST - holding.cost_lamports)
            if amount < MIN_BUY or free < amount + tx:
                continue
            if send({"side": "buy", "mint": mint, "quote_lamports": amount,
                     "max_slippage_bps": BUY_SLIPPAGE_BPS}):
                held.adds += 1
                held.last_add_ts = self.now_ts

        # 3. New entries on this batch's touched curves, strongest first.
        if slots > 0 and self.equity(state) >= EQUITY_FLOOR:
            ranked = []
            seen = set()
            for mint in touched:
                if mint in seen or mint in self.held:
                    continue
                seen.add(mint)
                kind = self.classify(state, mint)
                if kind is None:
                    continue
                buy_sol, sell_sol, _, _, _, _ = \
                    self.window_stats(self.tapes[mint])
                priority = {"momentum": 0, "dip": 1}[kind]
                ranked.append((priority, -(buy_sol - sell_sol), mint, kind))
            ranked.sort()
            first_buy = {"momentum": FIRST_BUY,
                         "dip": DIP_FIRST_BUY}
            for _, _, mint, kind in ranked:
                if slots <= 0:
                    break
                amount = min(state.max_buy_lamports(mint), first_buy[kind])
                if amount < MIN_BUY or free < amount + tx:
                    continue
                if send({"side": "buy", "mint": mint,
                         "quote_lamports": amount,
                         "max_slippage_bps": BUY_SLIPPAGE_BPS}):
                    self.held[mint] = Held(kind, self.now_ts)
                    self.bought_mints.add(mint)
                    self.campaigns[mint] = self.campaigns.get(mint, 0) + 1
                    slots -= 1

        # 4. Guardrail probes when the round-trip pace lags.
        done_coins = len(self.bought_mints | set(self.held))
        probes_open = sum(1 for h in self.held.values()
                          if h.kind == "probe")
        if slots > 0 and done_coins < self.pace_target() \
                and probes_open < MAX_PROBES_OPEN:
            seen = set()
            for mint in touched:
                if slots <= 0 or probes_open >= MAX_PROBES_OPEN \
                        or done_coins >= self.pace_target():
                    break
                if mint in seen or mint in self.held:
                    continue
                seen.add(mint)
                desperate = self.pace_target() - done_coins >= 4
                if not self.probe_ok(state, mint, desperate):
                    continue
                amount = min(state.max_buy_lamports(mint), PROBE_BUY)
                if amount < PROBE_BUY or free < amount + tx:
                    continue
                if send({"side": "buy", "mint": mint,
                         "quote_lamports": amount,
                         "max_slippage_bps": BUY_SLIPPAGE_BPS}):
                    self.held[mint] = Held("probe", self.now_ts)
                    self.bought_mints.add(mint)
                    self.campaigns[mint] = self.campaigns.get(mint, 0) + 1
                    slots -= 1
                    probes_open += 1
                    done_coins += 1
        return orders


strategy = Strategy()


def on_batch(state, batch):
    return strategy.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bot.run(on_batch)
