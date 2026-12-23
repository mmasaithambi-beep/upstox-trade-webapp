"""A strategy is a small, checked record. It is never executable code.

Anything that proposes strategies (the generator here, or an AI writing JSON) has to
fit this shape. Unknown fields and out-of-range values are refused.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, fields

from ..anomaly.features import FEATURES

# (side, option type, which strike). "near" is `distance` expected moves from the
# forward; "far" is `width` points further out.
TEMPLATES: dict[str, tuple[tuple[int, str, str], ...]] = {
    "bull_put_spread": ((-1, "PE", "near"), (+1, "PE", "far")),
    "bear_call_spread": ((-1, "CE", "near"), (+1, "CE", "far")),
    "iron_condor": ((-1, "PE", "near"), (+1, "PE", "far"), (-1, "CE", "near"), (+1, "CE", "far")),
    "bull_call_spread": ((+1, "CE", "near"), (-1, "CE", "far")),
    "bear_put_spread": ((+1, "PE", "near"), (-1, "PE", "far")),
    "long_strangle": ((+1, "PE", "near"), (+1, "CE", "near")),
}
# Conditions on what was known before the session. News is absent on purpose: it has no
# history to test against.
SIGNALS = {"vix_rank", "trend", *FEATURES}


@dataclass(frozen=True)
class Condition:
    """Trade only when `signal` is at or above (`>=`) or at or below (`<=`) `level`.

    vix_rank: share of the last 252 days with a lower VIX, 0 to 1
    trend:    NIFTY's distance from its 50-day average, %
    others:   the anomaly score from component 2
    """

    signal: str
    op: str
    level: float

    def __post_init__(self):
        if self.signal not in SIGNALS or self.op not in (">=", "<="):
            raise ValueError(f"unknown condition: {self}")
        if not isinstance(self.level, (int, float)) or not abs(self.level) <= 100:
            raise ValueError("level must be a number between -100 and 100")

    def holds(self, value: float | None) -> bool:
        if value is None:  # unknown is never a reason to trade
            return False
        return value >= self.level if self.op == ">=" else value <= self.level


@dataclass(frozen=True)
class StrategySpec:
    template: str
    min_days: int  # calendar days to expiry when chosen
    distance: float  # in expected moves (from VIX and time left)
    width: int | None  # points between bought and sold strikes
    take_profit: float | None  # exit at this share of the best case (see backtest)
    stop_loss: float | None  # exit at this share of the worst case
    exit_days: int  # close this many calendar days before expiry; 0 holds to expiry
    condition: Condition | None = None

    def __post_init__(self):
        def check(ok: bool, message: str) -> None:
            if not ok:
                raise ValueError(message)

        check(self.template in TEMPLATES, f"unknown template {self.template!r}")
        check(type(self.min_days) is int and 2 <= self.min_days <= 45, "min_days must be 2 to 45")
        check(0 <= self.distance <= 3, "distance must be 0 to 3")
        needs_width = any(leg[2] == "far" for leg in TEMPLATES[self.template])
        if needs_width:
            check(type(self.width) is int and 50 <= self.width <= 1000 and self.width % 50 == 0,
                  "width must be a multiple of 50 from 50 to 1000")
        else:
            check(self.width is None, f"{self.template} takes no width")
        check(self.take_profit is None or 0.1 <= self.take_profit <= 5, "take_profit out of range")
        check(self.stop_loss is None or 0.1 <= self.stop_loss < 1, "stop_loss out of range")
        check(type(self.exit_days) is int and 0 <= self.exit_days < self.min_days,
              "exit_days must be below min_days")
        check(self.condition is None or isinstance(self.condition, Condition), "bad condition")

    @classmethod
    def from_dict(cls, data: dict) -> StrategySpec:
        names = {f.name for f in fields(cls)}
        if set(data) != names:
            raise ValueError(f"fields must be exactly {sorted(names)}")
        condition = data["condition"]
        return cls(**{**data, "condition": Condition(**condition) if condition else None})

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    @property
    def id(self) -> str:
        """The same rules always have the same id, so repeats are recognised."""
        return hashlib.sha256(self.to_json().encode()).hexdigest()[:10]

    def describe(self) -> str:
        parts = [self.template.replace("_", " "), f"{self.min_days}+ days",
                 f"{self.distance:g} moves out"]
        if self.width:
            parts.append(f"{self.width} wide")
        if self.take_profit:
            parts.append(f"target {self.take_profit:.0%}")
        if self.stop_loss:
            parts.append(f"stop {self.stop_loss:.0%}")
        parts.append(f"exit {self.exit_days}d early" if self.exit_days else "hold to expiry")
        if self.condition:
            parts.append(f"if {self.condition.signal} {self.condition.op} {self.condition.level:g}")
        return ", ".join(parts)
