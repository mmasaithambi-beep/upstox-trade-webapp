"""How much worse than the recorded price a trade is assumed to fill.

This is an ASSUMPTION. History has no bid and ask prices. It should be replaced with
gaps measured from the live option chains the collector is saving.
"""

from __future__ import annotations

MIN_POINTS = 0.5
SHARE = 0.01


def fill_price(side: int, price: float, multiple: float = 1.0) -> float:
    """Pay more when buying, receive less when selling: 1% or half a point if larger."""
    gap = multiple * max(MIN_POINTS, SHARE * price)
    return price + gap if side > 0 else max(0.0, price - gap)
