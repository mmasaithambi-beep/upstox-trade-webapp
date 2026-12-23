"""Every new paper trade must be allowed here. When anything is unknown the answer is no.

The desk works out risk and equity itself from legs, cash and prices. It never accepts a
caller's own estimate. It judges only NEW positions: closing one is always allowed, because
refusing an exit would add risk.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta

from ..core.clock import IST, require_aware
from ..core.config import PAPER, PaperAccount
from ..core.store import Store

# Early exits can lose more than the worst case at expiry, and charges come on top. In 3,155
# backtested trades before 2025, 12 lost more than risk x 1.15 + Rs 200.
MARGIN_SHARE, MARGIN_RUPEES = 0.15, 200.0
MAX_SAME_BET = 2  # open positions that need the same thing from NIFTY
MAX_AGE = timedelta(minutes=15)  # an account older than this is not trusted


@dataclass(frozen=True)
class Leg:
    side: int  # +1 bought, -1 sold
    option_type: str  # CE or PE
    strike: float
    price: float  # premium per unit paid or received


@dataclass(frozen=True)
class Position:
    """An open or proposed position. `marks` are current prices, one per leg."""

    strategy_id: str
    expiry: date
    quantity: int
    legs: tuple[Leg, ...]
    marks: tuple[float | None, ...] = ()


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reasons: tuple[str, ...]
    risk: float  # rupees including the safety margin; infinite if unlimited or unreadable


def _number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def position_risk(p: Position) -> float:
    """Most this position should be able to lose, in rupees, with the safety margin."""
    sound = p.legs and type(p.quantity) is int and p.quantity > 0 and all(
        g.side in (-1, 1) and g.option_type in ("CE", "PE") and _number(g.strike)
        and g.strike > 0 and _number(g.price) and g.price >= 0 for g in p.legs)
    if not sound:
        return math.inf
    if sum(g.side for g in p.legs if g.option_type == "CE") < 0:
        return math.inf  # loses without limit as NIFTY rises

    def result(level: float) -> float:
        return sum(g.side * (max(0.0, level - g.strike if g.option_type == "CE"
                                 else g.strike - level) - g.price) for g in p.legs)

    # The payoff bends only at strikes, so the worst case is at one of them or at zero.
    worst = min(result(level) for level in [0.0, *(g.strike for g in p.legs)])
    return max(0.0, -worst * p.quantity) * (1 + MARGIN_SHARE) + MARGIN_RUPEES


def bet(p: Position) -> str:
    """What the position needs from NIFTY: "up", "down", "calm" or "a big move".

    Compares results well below, well above and in the middle of the strikes.
    """
    strikes = [g.strike for g in p.legs]
    middle = (min(strikes) + max(strikes)) / 2
    reach = max(strikes) - middle + 0.05 * middle

    def result(level: float) -> float:
        return sum(g.side * max(0.0, level - g.strike if g.option_type == "CE"
                                else g.strike - level) for g in p.legs)

    low, centre, high = (result(middle + d) for d in (-reach, 0, reach))
    tolerance = 0.1 * max(abs(low - centre), abs(high - centre), abs(high - low))
    if abs(high - low) > tolerance:
        return "up" if high > low else "down"
    return "calm" if centre > low else "a big move"


class RiskDesk:
    """Keeps its own record of equity, halts and decisions in the database."""

    def __init__(self, store: Store, account: PaperAccount = PAPER):
        self._con, self.account = store.con, account
        self._con.execute("""CREATE TABLE IF NOT EXISTS risk_events (
            seq BIGINT PRIMARY KEY, recorded_at TIMESTAMPTZ, day DATE, kind VARCHAR, equity DOUBLE,
            strategy_id VARCHAR, allowed BOOLEAN, risk DOUBLE, note VARCHAR)""")
        self._seen: datetime | None = None
        self._open_risk = math.inf
        self._bets: Counter[str] = Counter()
        # Current state, rebuilt from the record at every start by the same code that
        # keeps it up to date, so the two cannot disagree.
        self._seq, self._last = 0, None
        self._peak = self._equity = self._day_start = account.capital
        self._day, self._day_low = date.min, math.inf
        self._halt: str | None = None
        for row in self._con.execute("SELECT seq, recorded_at, day, kind, equity, note "
                                     "FROM risk_events ORDER BY seq").fetchall():
            self._apply(*row)

    def _apply(self, seq: int, at: datetime, day: date, kind: str, equity: float | None,
               note: str) -> None:
        self._seq, self._last = seq, at
        if kind == "equity":
            if day != self._day:
                self._day, self._day_start, self._day_low = day, self._equity, math.inf
            self._equity = equity
            self._day_low = min(self._day_low, equity)
            self._peak = max(self._peak, equity)
        elif kind == "halt":
            self._halt = note
        elif kind == "resume":
            self._halt, self._peak = None, self._equity

    def limits(self) -> dict[str, float]:
        """Limits in rupees."""
        a = self.account
        return {"risk per trade": a.capital * a.max_risk_per_trade,
                "total open risk": a.capital * a.max_open_risk,
                "loss in a day": a.capital * a.max_daily_loss,
                "fall from peak": a.capital * a.max_drawdown}

    def _log(self, at: datetime, kind: str, note: str = "", equity: float | None = None,
             strategy: str | None = None, allowed: bool | None = None,
             risk: float | None = None) -> None:
        if self._last and require_aware(at) < self._last:
            raise ValueError("risk events must be recorded in time order")
        day = at.astimezone(IST).date()
        self._con.execute("INSERT INTO risk_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [
            self._seq + 1, at, day, kind, equity, strategy, allowed,
            risk if risk is None or math.isfinite(risk) else None, note])
        self._apply(self._seq + 1, at, day, kind, equity, note)

    # --- account ---------------------------------------------------------------------

    def observe(self, at: datetime, cash: float, positions: list[Position]) -> float | None:
        """Record the account as it stands. Returns equity, or None if it cannot be valued.

        `cash` is capital plus all premiums received less premiums and charges paid.
        """
        self._seen, self._open_risk = None, math.inf
        priced = _number(cash) and all(
            len(p.marks) == len(p.legs) and all(_number(m) and m >= 0 for m in p.marks)
            for p in positions)
        if not priced:
            self._log(at, "unpriced", "an open position has no price")
            return None
        equity = cash + sum(g.side * m * p.quantity for p in positions
                            for g, m in zip(p.legs, p.marks))
        self._log(at, "equity", equity=equity)
        self._seen, self._open_risk = at, sum(position_risk(p) for p in positions)
        self._bets = Counter(bet(p) for p in positions)
        peak, limit = self.peak(), self.limits()["fall from peak"]
        if equity <= peak - limit and not self.halted():
            self._log(at, "halt", f"equity {equity:,.0f} is Rs {peak - equity:,.0f} below its peak")
        return equity

    def peak(self) -> float:
        """Highest equity since the last review; starts from the capital."""
        return self._peak

    def day_loss(self, day: date) -> float:
        """Largest loss seen on `day` against the last equity of an earlier day."""
        return max(0.0, self._day_start - self._day_low) if day == self._day else 0.0

    # --- halts -------------------------------------------------------------------------

    def halted(self) -> str | None:
        """Why trading is halted, or None."""
        return self._halt

    def halt(self, at: datetime, why: str) -> None:
        self._log(at, "halt", why or "stopped by hand")

    def resume(self, at: datetime, review: str) -> None:
        """End a halt after a person has reviewed it. The peak restarts from today's equity."""
        if not self.halted():
            raise ValueError("trading is not halted")
        if len(review.split()) < 3:
            raise ValueError("write what you reviewed, in at least three words")
        self._log(at, "resume", review, equity=self._equity)

    # --- decisions -----------------------------------------------------------------------

    def check(self, at: datetime, order: Position) -> Decision:
        """May this position be opened now? Every answer is recorded.

        An allowed order counts as open until the next `observe`, so several orders in a
        row cannot slip past the total together.
        """
        limits, day = self.limits(), require_aware(at).astimezone(IST).date()
        risk, reasons = position_risk(order), []
        if why := self.halted():
            reasons.append(f"trading is halted: {why}")
        if self._seen is None or not timedelta(0) <= at - self._seen <= MAX_AGE:
            reasons.append("the account's current value is unknown")
        elif self._open_risk + risk > limits["total open risk"]:
            reasons.append(f"open risk would exceed Rs {limits['total open risk']:,.0f}")
        if self.day_loss(day) >= limits["loss in a day"]:
            reasons.append(f"lost Rs {limits['loss in a day']:,.0f} or more today")
        if not math.isfinite(risk):
            reasons.append("the loss is unlimited or the order is unreadable")
        elif risk > limits["risk per trade"]:
            reasons.append(f"too risky alone: Rs {risk:,.0f} with the safety margin, "
                           f"over Rs {limits['risk per trade']:,.0f}")
        if math.isfinite(risk):
            kind = bet(order)
            if self._bets[kind] >= MAX_SAME_BET:
                reasons.append(f"{MAX_SAME_BET} open trades already need NIFTY to do the same: {kind}")
        if order.expiry < day:
            reasons.append("the options have expired")
        if not reasons:
            self._open_risk += risk
            self._bets[bet(order)] += 1
        self._log(at, "decision", "; ".join(reasons) or json.dumps(asdict(order), default=str),
                  strategy=order.strategy_id, allowed=not reasons, risk=risk)
        return Decision(not reasons, tuple(reasons), risk)
