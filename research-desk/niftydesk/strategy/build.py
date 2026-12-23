"""Turn a strategy and a market state into specific option legs, or a reason why not."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

from .market import MarketState
from .payoff import Leg, extremes, net_premium
from .spec import TEMPLATES, StrategySpec

MAX_STRIKE_GAP = 50  # points between the wanted strike and the nearest one that traded


@dataclass(frozen=True)
class Proposal:
    """A position for ONE lot. How many lots, if any, is for the risk component to decide.

    Prices are the previous session's closes. They choose strikes and estimate risk; they
    are not the prices a trade would get.
    """

    strategy_id: str
    decided_from: date
    legs: tuple[Leg, ...]
    lot_size: int
    premium: float  # rupees for one lot; positive is received
    worst_case: float  # rupees for one lot, negative
    best_case: float  # rupees for one lot; may be infinite

    @property
    def expiry(self) -> date:
        return self.legs[0].expiry


def propose(spec: StrategySpec, state: MarketState) -> Proposal | str:
    """A Proposal, or a short reason for not trading."""
    c = spec.condition
    if c and not c.holds(state.signals.get(c.signal)):
        return "condition not met"
    first = state.next_day or state.day
    expiry = min((e for e, _ in state.chain
                  if (e - state.day).days >= spec.min_days and e > first), default=None)
    if expiry is None:
        return "no suitable expiry"
    if expiry not in state.lots:
        return "lot size unknown"

    forward, move = state.forward(expiry), state.expected_move(expiry)
    near: dict[str, float] = {}
    legs = []
    for side, kind, which in TEMPLATES[spec.template]:
        prices = state.chain.get((expiry, kind), {})
        outward = 1 if kind == "CE" else -1
        if kind not in near:
            wanted = forward + outward * spec.distance * move
            strike = min(prices, key=lambda k: (abs(k - wanted), k), default=None)
            if strike is None or abs(strike - wanted) > MAX_STRIKE_GAP:
                return "no traded strike near the target"
            near[kind] = strike
        strike = near[kind] + (outward * spec.width if which == "far" else 0)
        if strike not in prices:
            return "protective strike did not trade"
        legs.append(Leg(side, kind, strike, expiry, prices[strike]))
    if spec.template == "iron_condor" and near["PE"] > near["CE"]:
        return "strikes overlap"

    worst, best = extremes(legs)
    if not math.isfinite(worst):
        raise ValueError(f"{spec.template} has unlimited loss")  # templates make this impossible
    if best <= 0 or worst >= 0:
        # Closing prices of different options are not simultaneous and can disagree.
        return "closing prices are inconsistent"
    lot = state.lots[expiry]
    return Proposal(spec.id, state.day, tuple(legs), lot, net_premium(legs) * lot,
                    worst * lot, best * lot)


def exit_levels(spec: StrategySpec, legs: tuple[Leg, ...]) -> tuple[float, float]:
    """(target, stop) in points per unit, both positive; infinite when there is none.

    The target is a share of the best case or, where that is unlimited, of the premium paid.
    The stop is a share of the worst case.
    """
    worst, best = extremes(list(legs))
    base = best if math.isfinite(best) else -net_premium(list(legs))
    return (spec.take_profit * base if spec.take_profit else math.inf,
            spec.stop_loss * -worst if spec.stop_loss else math.inf)
