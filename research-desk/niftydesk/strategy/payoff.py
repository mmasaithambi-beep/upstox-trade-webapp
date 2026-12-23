"""What a set of option legs can win or lose at expiry. Exact, with no pricing model."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Leg:
    side: int  # +1 bought, -1 sold
    option_type: str  # CE or PE
    strike: float
    expiry: date
    price: float  # premium per unit

    def value_at_expiry(self, spot: float) -> float:
        intrinsic = spot - self.strike if self.option_type == "CE" else self.strike - spot
        return self.side * max(0.0, intrinsic)


def net_premium(legs: list[Leg]) -> float:
    """Per unit: positive when premium is received, negative when it is paid."""
    return -sum(leg.side * leg.price for leg in legs)


def extremes(legs: list[Leg]) -> tuple[float, float]:
    """(worst, best) result per unit at expiry, before costs. May be infinite.

    The payoff is a set of straight lines that bend only at strikes, so checking zero,
    every strike and the slope beyond the last strike covers every possible price.
    """
    if len({leg.expiry for leg in legs}) != 1:
        raise ValueError("all legs must share one expiry")
    prices = [0.0, *(leg.strike for leg in legs)]
    results = [net_premium(legs) + sum(leg.value_at_expiry(p) for leg in legs) for p in prices]
    slope = sum(leg.side for leg in legs if leg.option_type == "CE")
    worst = -math.inf if slope < 0 else min(results)
    best = math.inf if slope > 0 else max(results)
    return worst, best
