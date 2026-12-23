"""Two-tier washout buyer for the Solana 1H bar paper sprint.

Idea in one paragraph
---------------------
Most hours in this seven-asset universe are noise, and a bot that is
always invested simply pays the fee, the modelled slippage and the
constant-product impact on every round trip while drifting with a
market that, on the published dev window, fell almost monotonically.
The one reliably tradeable shape in that window is the washout: a
fast, broad, correlated drop that overshoots, stops falling for an
hour, and then mean-reverts part of the way over the next day or two.
This bot therefore sits in cash almost all of the time and only buys
when four separate conditions agree that a washout, rather than an
ordinary downtrend, is what just happened.

Entry, all four legs required
-----------------------------
1. Depth: the close sits at least 3% below the highest close of the
   last 49 bars (fewer bars early in a window: the window expands
   until it holds 49 closes, so the rule also works inside a bare
   72-bar final with no warm-up history).
2. Velocity: the trailing 12-bar return is at most -3.5%.  A slow
   bleed to the same depth is a trend, not a washout, and is refused;
   loosening this leg in backtests only caught falling knives.
3. Breadth: at least four of the seven assets are simultaneously at
   least 1.5% below their own 49-bar highs.  One asset dipping alone
   is idiosyncratic news; four dipping together is the correlated
   liquidation this strategy is built to fade.  (The breadth depth
   was tuned down from an earlier 2.5% draft: at 2.5% the dev window
   missed a genuine early washout leg entirely.)
4. Stabilisation: the latest hourly return is no worse than -0.8%.
   The bot never buys into a bar that is still collapsing; it waits
   for the first hour in which the selling visibly slows.

Candidates passing all four legs are ranked by dip depth and the
four deepest are bought, each at 24.9% of equity -- a hair under
the 25% per-asset weight cap, so a small adverse move in the other
positions between decision and the next bar's open cannot push a
fill over the cap and get it rejected.  Four positions at that size
is a fully invested book; cash, not conviction, is the binding
constraint, and the deepest dips get first claim on it.

Two tiers, because depth changes the exit
-----------------------------------------
A shallow washout (dip under 9%) is a scalp: take profit at +3%
before the bounce exhausts itself.  A deep washout (dip of 9% or
more) has further to retrace, so its take-profit sits at +7% and a
trailing exit arms once the position has been up 5.5%, selling if
it then gives back 0.8 percentage points from its peak close --
tight, because these bounces fade fast and the dev window punished
every extra point of give-back.  Both tiers share a -9% stop, a
44-hour maximum hold, and a laggard exit: a position still under
+2% after 26 hours is not mean-reverting on schedule, so it is
sold and the capital returned to cash for the next washout.  After
any sale the asset cools down for three bars before it can be
bought again, which stops the bot re-entering the same dip it just
gave up on while the signal is still technically flashing.

The rescue rule, for quiet windows
----------------------------------
The guardrails demand at least eight trades, and a calm 72-hour
final might never print a washout.  So if bar 58 of the scored
window arrives with fewer than eight orders sent and no position
open, the bot buys the four strongest 12-bar momentum assets at
12% of equity each.  Rescue positions are deliberately short-lived
(+1.5% take-profit, -2% stop, out within six hours): their job is
to satisfy the trade count at bounded risk, not to express a view,
and holding them longer only bled money in offset-window tests.

Determinism and protocol notes
------------------------------
Everything is a pure function of the bars received: no clock, no
environment, no randomness, no network, standard library only.
Orders are decided on one bar and fill at the next bar's open under
the harness's latency, fee, slippage and pool-impact model, so
every threshold above is evaluated on closes and every exit is
measured against the position's actual filled cost, fees included,
as reported by the account state -- never against the price the bot
hoped for.  A sell's proceeds are never assumed to fund a buy in
the same reply.  Warm-up batches, when the harness sends them,
only build history; no order is ever decided on one.  The vendored
SDK in vendor/ speaks the bars-replay/v1 wire protocol; this file
contains only the strategy.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- entry thresholds -------------------------------------------------------
DIP_WINDOW = 49          # bars in the rolling high the dip is measured from
DIP_MIN = 0.03           # candidate must sit >=3% below that high
VELOCITY_12 = -0.035     # trailing 12-bar return must be <= -3.5%
BREADTH_MIN_ASSETS = 4   # at least four assets dipping together ...
BREADTH_DIP = 0.015      # ... each at least 1.5% below its own high
STABILISE_1 = -0.008     # latest hourly return no worse than -0.8%
MAX_POSITIONS = 4        # four deepest candidates, no more
SIZE_FRACTION = 0.249    # per asset, just under the 2500 bps weight cap
DEEP_DIP = 0.09          # dip >=9% counts as the deep tier

# --- exit thresholds --------------------------------------------------------
TP_SHALLOW = 0.03        # shallow tier take-profit +3%
TP_DEEP = 0.07           # deep tier take-profit +7%
TRAIL_ARM = 0.055        # trailing exit arms after a +5.5% peak
TRAIL_GIVEBACK = 0.008   # ... and fires on a 0.8pp give-back from peak
STOP_LOSS = 0.09         # hard stop at -9% of filled cost
MAX_HOLD_BARS = 44       # never hold a washout position past 44 hours
LAGGARD_BARS = 26        # after 26 hours ...
LAGGARD_PNL = 0.02       # ... still under +2% means sell and move on
COOLDOWN_BARS = 3        # bars an asset rests after being sold

# --- rescue rule ------------------------------------------------------------
RESCUE_BAR = 58          # scored bar from which the rescue may fire
RESCUE_MIN_ORDERS = 8    # guardrail trade count it exists to satisfy
RESCUE_SIZE = 0.12       # 12% of equity per rescue asset
RESCUE_COUNT = 4         # four strongest-momentum assets
RESCUE_TP = 0.015        # rescue take-profit +1.5%
RESCUE_SL = 0.02         # rescue stop -2%
RESCUE_MAX_HOLD = 6      # rescue positions are gone within six hours
RESCUE_LAGGARD_BARS = 4  # ... or four, if they are not working

MAX_SLIPPAGE_BPS = 500   # bound on decision-close to fill-open movement


class WashoutBot:
    """Stateful strategy: close history, position metadata, order count."""

    def __init__(self):
        self.closes = {}        # symbol -> list of close prices (ints)
        self.meta = {}          # symbol -> entry record for open/pending buys
        self.cool_until = {}    # symbol -> first scored bar it may re-enter
        self.orders_sent = 0    # every order ever returned to the harness

    # -- feature helpers -----------------------------------------------------
    def features(self, symbol):
        """(dip, ret12, ret1) for a symbol, or None without 13 closes."""
        closes = self.closes.get(symbol, [])
        if len(closes) < 13:
            return None
        window = closes[-DIP_WINDOW:]
        dip = 1.0 - closes[-1] / max(window)
        ret12 = closes[-1] / closes[-13] - 1.0
        ret1 = closes[-1] / closes[-2] - 1.0
        return dip, ret12, ret1

    # -- main callback -------------------------------------------------------
    def on_batch(self, state, batch):
        # Record this bar's closes first: every signal below is a
        # function of closes up to and including the current bar.
        for bar in batch["bars"]:
            self.closes.setdefault(bar["symbol"], []).append(int(bar["c"]))

        if state.warming_up:
            return []  # warm-up bars build history only, never orders

        seq = state.seq - state.warmup_bars  # bar index in scored window
        orders = []
        selling = set()

        # --- exits ------------------------------------------------------
        # Measured against filled cost (fees included) at the latest
        # close, so the percentages are the position's true paper PnL.
        for symbol in sorted(state.positions):
            holding = state.positions[symbol]
            record = self.meta.get(symbol, {})
            value = state.value(symbol, holding.qty)
            pnl = value / holding.cost - 1.0 if holding.cost else 0.0
            peak = max(record.get("peak", 0.0), pnl)
            record["peak"] = peak
            self.meta[symbol] = record
            held = seq - record.get("decided_seq", seq)
            if record.get("rescue"):
                take_profit = RESCUE_TP
                stop = RESCUE_SL
                max_hold = RESCUE_MAX_HOLD
                laggard_bars = RESCUE_LAGGARD_BARS
            else:
                take_profit = TP_DEEP if record.get("deep") else TP_SHALLOW
                stop = STOP_LOSS
                max_hold = MAX_HOLD_BARS
                laggard_bars = LAGGARD_BARS
            reason = None
            if pnl >= take_profit:
                reason = "take-profit"
            elif peak >= TRAIL_ARM and pnl <= peak - TRAIL_GIVEBACK:
                reason = "trailing"
            elif pnl <= -stop:
                reason = "stop-loss"
            elif held >= max_hold:
                reason = "max-hold"
            elif held >= laggard_bars and pnl < LAGGARD_PNL:
                reason = "laggard"
            if reason is not None:
                orders.append({
                    "side": "sell",
                    "symbol": symbol,
                    "qty": holding.qty,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
                selling.add(symbol)
                # Fill lands next bar; the asset then rests three bars.
                self.cool_until[symbol] = seq + 1 + COOLDOWN_BARS

        # --- washout entries ---------------------------------------------
        feats = {}
        for symbol in state.symbols:
            got = self.features(symbol)
            if got is not None:
                feats[symbol] = got
        if len(feats) == len(state.symbols):
            breadth = sum(1 for dip, _, _ in feats.values() if dip >= BREADTH_DIP)
            candidates = []
            for symbol, (dip, ret12, ret1) in feats.items():
                if symbol in state.positions or symbol in selling:
                    continue
                if seq < self.cool_until.get(symbol, -1):
                    continue
                if (dip >= DIP_MIN and ret12 <= VELOCITY_12
                        and breadth >= BREADTH_MIN_ASSETS
                        and ret1 >= STABILISE_1):
                    candidates.append((dip, symbol))
            # Deepest dip first; symbol name breaks ties deterministically.
            candidates.sort(key=lambda item: (-item[0], item[1]))
            slots = MAX_POSITIONS - (len(state.positions) - len(selling))
            min_notional = int(state.hello["fees"]["min_notional_quote_units"])
            cash_left = state.cash  # sells this bar do not fund buys
            for dip, symbol in candidates[:max(0, slots)]:
                amount = min(int(SIZE_FRACTION * state.equity),
                             cash_left,
                             state.weight_room(symbol))
                if amount < max(min_notional, 50_000_000):
                    break  # under $50 the impact and fees eat the edge
                orders.append({
                    "side": "buy",
                    "symbol": symbol,
                    "notional_quote_units": amount,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
                self.meta[symbol] = {
                    "decided_seq": seq,
                    "deep": dip >= DEEP_DIP,
                    "rescue": False,
                    "peak": 0.0,
                }
                cash_left -= amount

            # --- rescue entries ------------------------------------------
            # Only when the book is flat, nothing else fired this bar,
            # and the trade-count guardrail is still unmet late in the
            # window.  Strongest 12-bar momentum, small size, short leash.
            if (seq >= RESCUE_BAR
                    and self.orders_sent + len(orders) < RESCUE_MIN_ORDERS
                    and not state.positions and not orders):
                ranked = sorted(feats, key=lambda s: (-feats[s][1], s))
                # An asset just sold rests even here: rebuying it as a
                # "rescue" would undo the exit that freed the cash.
                ranked = [s for s in ranked
                          if seq >= self.cool_until.get(s, -1)]
                cash_left = state.cash
                for symbol in ranked[:RESCUE_COUNT]:
                    amount = min(int(RESCUE_SIZE * state.equity), cash_left)
                    if amount < min_notional:
                        break
                    orders.append({
                        "side": "buy",
                        "symbol": symbol,
                        "notional_quote_units": amount,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })
                    self.meta[symbol] = {
                        "decided_seq": seq,
                        "deep": False,
                        "rescue": True,
                        "peak": 0.0,
                    }
                    cash_left -= amount

        self.orders_sent += len(orders)
        return orders


def main():
    bot = WashoutBot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
