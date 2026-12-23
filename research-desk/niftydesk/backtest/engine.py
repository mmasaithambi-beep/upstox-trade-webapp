"""Replay one strategy, one lot and one position at a time.

Timeline of a trade:
  evening of day D    decide, using only what was public (strategy.market)
  close of day D+1    enter, only if every leg really traded that day
  each later close    compare the position with its target and stop
  the NEXT close      exit if one was reached, again only if every leg traded
  expiry              settle against the index if still open

NSE's closing price for an option averages its last half hour of trading. Closes of
different options agree with each other within about 3 points; opening prices disagree by
15 to 20, more than most spreads earn, so they are not used.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date

from ..costs.charges import expiry_charges, order_charges
from ..costs.slippage import fill_price
from ..strategy.build import Proposal, propose
from ..strategy.market import Chain, MarketState
from ..strategy.payoff import Leg, extremes, net_premium
from ..strategy.spec import StrategySpec


@dataclass(frozen=True)
class Trade:
    decided: date
    entered: date
    exited: date
    why: str  # target, stop, time or expiry
    expiry: date
    quantity: int
    legs: tuple[tuple[int, str, float, float, float], ...]  # side, type, strike, in, out
    gross: float  # rupees at recorded prices, before slippage and charges
    slippage: float
    charges: float
    net: float
    risk: float  # worst case at the entry fills, rupees, positive


def _prices(chain: Chain | None, legs: tuple[Leg, ...]) -> list[float] | None:
    """Closing price of every leg, or None unless all of them traded."""
    if chain is None:
        return None
    found = [chain.get((g.expiry, g.option_type), {}).get(g.strike) for g in legs]
    return None if None in found else found


def simulate(
    spec: StrategySpec, states: list[MarketState], prices: Mapping[date, Chain],
    settlements: Mapping[date, float],
    max_risk: float, slippage: float = 1.0,
) -> tuple[list[Trade], Counter]:
    """(trades, reasons for not trading).

    `states` are for decisions, `prices` for fills, and `settlements` holds one index level
    per session.
    """
    sessions = sorted(settlements)
    trades: list[Trade] = []
    skipped: Counter = Counter()
    for state in states:
        if trades and state.day < trades[-1].exited:
            continue
        proposal = propose(spec, state)
        if not isinstance(proposal, Proposal):
            skipped[proposal] += 1
            continue
        result = _trade(spec, proposal, state.next_day, prices, sessions, settlements,
                        max_risk, slippage)
        if isinstance(result, Trade):
            trades.append(result)
        else:
            skipped[result] += 1
    return trades, skipped


def _trade(spec, proposal, entry_day, chains, sessions, settlements, max_risk, slippage):
    expiry, quantity = proposal.expiry, proposal.lot_size
    if entry_day is None or expiry > sessions[-1]:
        return "outcome not in the data"
    # A holiday declared after listing moves expiry to the session before.
    last_day = max(d for d in sessions if d <= expiry)
    # Last session at least `exit_days` before expiry; the calendar is known in advance.
    leave_by = max((d for d in sessions if (expiry - d).days >= spec.exit_days), default=None)
    if spec.exit_days == 0:
        leave_by = last_day
    if entry_day >= min(leave_by, last_day):
        return "no time to hold"

    seen = _prices(chains.get(entry_day), proposal.legs)
    if seen is None:
        return "a leg did not trade on entry day"
    legs = tuple(replace(g, price=fill_price(g.side, p, slippage))
                 for g, p in zip(proposal.legs, seen))
    worst, best = extremes(list(legs))
    if best <= 0:
        return "no possible profit at the entry price"
    if -worst * quantity > max_risk:
        return "over the risk limit"

    target = stop = math.inf
    if spec.take_profit:  # with no best case (long strangle): a share of the premium paid
        target = spec.take_profit * (best if math.isfinite(best) else -net_premium(list(legs)))
    if spec.stop_loss:
        stop = spec.stop_loss * -worst

    why = ""
    for day in (d for d in sessions if entry_day < d <= last_day):
        prices = _prices(chains.get(day), proposal.legs)
        if day == last_day:
            break
        if not why and spec.exit_days and day >= leave_by:
            why = "time"
        if prices is None:
            continue  # cannot judge or leave a position whose legs did not trade
        if why:
            out = [fill_price(-g.side, p, slippage) for g, p in zip(legs, prices)]
            costs = sum(order_charges(day, -g.side, p, quantity) for g, p in zip(legs, out))
            return _record(proposal, entry_day, day, why, legs, seen, out, prices, costs, worst)
        value = sum(g.side * (p - g.price) for g, p in zip(legs, prices))
        if value >= target:
            why = "target"
        elif value <= -stop:
            why = "stop"

    spot = settlements[last_day]
    out = [abs(g.value_at_expiry(spot)) for g in legs]
    costs = sum(expiry_charges(last_day, g.side, v, spot, quantity) for g, v in zip(legs, out))
    return _record(proposal, entry_day, last_day, "expiry", legs, seen, out, out, costs, worst)


def _record(proposal, entered, exited, why, legs, seen, out, out_seen, exit_costs, worst) -> Trade:
    q = proposal.lot_size
    gross = q * sum(g.side * (b - a) for g, a, b in zip(legs, seen, out_seen))
    filled = q * sum(g.side * (b - g.price) for g, b in zip(legs, out))
    charges = exit_costs + sum(order_charges(entered, g.side, g.price, q) for g in legs)
    return Trade(
        proposal.decided_from, entered, exited, why, proposal.expiry, q,
        tuple((g.side, g.option_type, g.strike, a, b) for g, a, b in zip(legs, seen, out_seen)),
        gross, gross - filled, charges, filled - charges, -worst * q)
