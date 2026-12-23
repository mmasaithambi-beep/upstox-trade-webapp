"""Follows strategies forward with pretend money, at quotes really on offer.

Same timeline as the backtest: decide from the previous session's end-of-day files, open in
the last half hour of the session, judge target and stop once a day in that half hour, and
leave the following session. It buys at the ask and sells at the bid; without a usable
quote it does not trade. The risk desk must allow every new position.

Every event is added to the experiment record, and the whole state is rebuilt from it at
each start, so there is no second version of the truth.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timedelta

from ..core.clock import IST, OPEN
from ..core.config import PAPER
from ..core.experiments import Ledger
from ..core.store import Store
from ..costs.charges import expiry_charges, order_charges
from ..data.live import Quote, latest_quotes
from ..data.settlement import settlement_levels
from ..risk import desk as risk
from ..strategy.build import Proposal, exit_levels, propose
from ..strategy.generate import stored
from ..strategy.market import MIN_CONTRACTS, MarketState, market_states
from ..strategy.payoff import Leg, extremes
from ..strategy.spec import StrategySpec

# Followed to test the system and measure real bid-ask gaps. Both FAILED validation: luck
# could explain their results. Agreed with the owner on 23 December 2026.
PRACTICE = ("8081b2acb3", "24af657e96")

WINDOW = timedelta(minutes=30)  # trades happen this long before the close
LAST_CHANCE = timedelta(minutes=6)  # after this a missing quote ends the day's attempt

Session = Callable[[date], "tuple[datetime, datetime] | None"]  # hours, or None if closed


@dataclass
class Trade:
    id: str
    strategy_id: str
    label: str  # "unproven" or "validated"
    decided: date
    opened: datetime
    expiry: date
    quantity: int
    legs: tuple[Leg, ...]  # priced at the fills
    mids: tuple[float, ...]  # halfway between bid and ask at entry
    charges: float
    spec: StrategySpec
    why: str = ""  # set when it should be closed at the next session
    judged: date | None = None
    closed: date | None = None
    out: tuple[float, ...] = ()
    out_mids: tuple[float, ...] = ()  # empty when settled at expiry
    net: float | None = None

    @property
    def paid(self) -> float:
        """Rupees paid to open, before charges; negative when premium was received."""
        return self.quantity * sum(g.side * g.price for g in self.legs)


def _latest_state(store: Store, today: date) -> MarketState | None:
    view = store.as_of(datetime.combine(today, OPEN, IST))
    states = market_states(view, since=today - timedelta(days=15))
    return states[-1] if states else None


class PaperDesk:
    """`session` is the exchange calendar. The last three arguments exist for testing."""

    def __init__(self, store: Store, session: Session, practice: tuple[str, ...] = PRACTICE,
                 quotes: Callable[[datetime], dict] | None = None,
                 state: Callable[[date], MarketState | None] | None = None,
                 levels: Callable[[date, datetime], dict[date, float]] | None = None):
        self.store, self.session = store, session
        self.ledger, self.risk = Ledger(store), risk.RiskDesk(store)
        self._quotes = quotes or (lambda now: latest_quotes(store, now))
        self._state = state or (lambda today: _latest_state(store, today))
        self._levels = levels or (lambda since, now: settlement_levels(store.as_of(now), since))
        self.trades: dict[str, Trade] = {}
        self.done: dict[tuple[str, date], str] = {}  # (strategy, day) -> outcome
        for event, body in store.con.execute(
                "SELECT event, payload FROM experiment_events WHERE event LIKE 'PAPER_%' "
                "ORDER BY seq").fetchall():
            self._apply(event, json.loads(body))
        self.strategies = self._followed(practice)

    def _followed(self, practice: tuple[str, ...]) -> dict[str, tuple[str, StrategySpec]]:
        tables = {r[0] for r in self.store.con.execute(
            "SELECT table_name FROM information_schema.tables").fetchall()}
        if "strategies" not in tables:
            return {}
        passed = {r[0] for r in self.store.con.execute(
            "SELECT strategy_id FROM verdicts WHERE stage = 'holdout' AND passed").fetchall()
            } if "verdicts" in tables else set()
        return {s.id: ("validated" if s.id in passed else "unproven", s)
                for _, s in stored(self.store, usable_only=False)
                if s.id in passed or s.id in practice}

    # --- the record ------------------------------------------------------------------

    def _record(self, event: str, strategy: str, body: dict) -> None:
        body = json.loads(json.dumps({"strategy_id": strategy, **body}, default=str))
        self.ledger.note(f"paper:{strategy}", event, body)
        self._apply(event, body)

    def _apply(self, event: str, b: dict) -> None:
        if event == "PAPER_OPEN":
            t = b["trade"]
            expiry = date.fromisoformat(t["expiry"])
            opened = datetime.fromisoformat(t["opened"])
            self.trades[t["id"]] = Trade(
                t["id"], b["strategy_id"], t["label"], date.fromisoformat(t["decided"]), opened,
                expiry, t["quantity"],
                tuple(Leg(s, k, x, expiry, p) for s, k, x, p in t["legs"]),
                tuple(t["mids"]), t["charges"], StrategySpec.from_dict(t["spec"]))
            self.done[b["strategy_id"], opened.astimezone(IST).date()] = "opened"
        elif event == "PAPER_JUDGE":
            t = self.trades[b["id"]]
            t.judged, t.why = date.fromisoformat(b["day"]), b["why"]
        elif event == "PAPER_CLOSE":
            t = self.trades[b["id"]]
            t.closed, t.why, t.net = date.fromisoformat(b["day"]), b["why"], b["net"]
            t.out, t.out_mids = tuple(b["out"]), tuple(b["mids"])
        elif event == "PAPER_SKIP":
            self.done[b["strategy_id"], date.fromisoformat(b["day"])] = b["reason"]

    def open_trades(self) -> list[Trade]:
        return [t for t in self.trades.values() if t.closed is None]

    def cash(self) -> float:
        return PAPER.capital + sum(
            t.net if t.closed else -t.paid - t.charges for t in self.trades.values())

    # --- one step ----------------------------------------------------------------------

    def step(self, now: datetime) -> list[str]:
        """Do whatever is due now. Everything in a step is saved, or nothing is."""
        self.store.con.execute("BEGIN")
        try:
            lines = self._step(now)
            self.store.con.execute("COMMIT")
        except BaseException:
            self.store.con.execute("ROLLBACK")
            raise
        return lines

    def _step(self, now: datetime) -> list[str]:
        today, lines = now.astimezone(IST).date(), self.settle(now)
        hours = self.session(today)
        if not hours or not hours[0] <= now <= hours[1]:
            return lines
        closing = now >= hours[1] - WINDOW
        if not closing and not self.open_trades():
            return lines
        quotes = self._quotes(now)
        if not quotes:
            return [*lines, "paper: no live quotes"]
        if closing:
            for t in self.open_trades():
                lines += self._close_or_judge(t, today, quotes)
        self.risk.observe(now, self.cash(), [_position(t, quotes) for t in self.open_trades()])
        if closing:
            for strategy in self.strategies:
                if (strategy, today) not in self.done:
                    lines += self._consider(strategy, now, today, quotes,
                                            now >= hours[1] - LAST_CHANCE)
        return lines

    def settle(self, now: datetime) -> list[str]:
        """Close expired trades once the settlement level has been published."""
        expired = [t for t in self.open_trades() if t.expiry <= now.astimezone(IST).date()]
        if not expired:
            return []
        levels = self._levels(min(t.expiry for t in expired) - timedelta(days=15), now)
        lines = []
        for t in expired:
            if not levels or max(levels) < t.expiry:
                continue
            # A holiday declared after listing moves expiry to the session before.
            day = max(d for d in levels if d <= t.expiry)
            spot = levels[day]
            out = tuple(abs(g.value_at_expiry(spot)) for g in t.legs)
            charges = sum(expiry_charges(day, g.side, v, spot, t.quantity)
                          for g, v in zip(t.legs, out))
            lines.append(self._close(t, day, "expiry", out, (), charges))
        return lines

    def _close(self, t: Trade, day: date, why: str, out, mids, charges: float) -> str:
        received = t.quantity * sum(g.side * v for g, v in zip(t.legs, out))
        net = received - t.paid - t.charges - charges
        self._record("PAPER_CLOSE", t.strategy_id, {
            "id": t.id, "day": day, "why": why, "out": out, "mids": mids,
            "charges": charges, "net": net})
        return f"paper: closed {t.id} ({why}), net Rs {net:,.0f}"

    def _close_or_judge(self, t: Trade, today: date, quotes: dict) -> list[str]:
        if today >= t.expiry or today <= t.opened.astimezone(IST).date() or t.judged == today:
            return []
        why = t.why or ("time" if self._must_leave(t.spec, t.expiry, today) else "")
        found = [quotes.get((t.expiry, g.option_type, g.strike)) for g in t.legs]
        if not all(q and q.closable(g.side) for q, g in zip(found, t.legs)):
            return [f"paper: {t.id} waits, a leg has no usable quote"]
        if why:
            if not all(q.size(-g.side) >= t.quantity or q.bid == 0 for q, g in zip(found, t.legs)):
                return [f"paper: {t.id} waits, too little on offer"]
            out = [q.price(-g.side) for q, g in zip(found, t.legs)]
            charges = sum(order_charges(today, -g.side, p, t.quantity) for g, p in zip(t.legs, out))
            return [self._close(t, today, why, out, [q.mid for q in found], charges)]
        value = sum(g.side * (q.mid - g.price) for g, q in zip(t.legs, found))
        target, stop = exit_levels(t.spec, t.legs)
        why = "target" if value >= target else "stop" if value <= -stop else ""
        self._record("PAPER_JUDGE", t.strategy_id, {
            "id": t.id, "day": today, "points": round(value, 4), "why": why})
        return [f"paper: {t.id} reached its {why}, closes next session"] if why else []

    def _must_leave(self, spec: StrategySpec, expiry: date, today: date) -> bool:
        """Is this the last session at least `exit_days` before expiry?"""
        if not spec.exit_days:
            return False
        following = next(d for n in range(1, 15)
                         if self.session(d := today + timedelta(days=n)))
        return (expiry - following).days < spec.exit_days

    def _consider(self, strategy: str, now: datetime, today: date, quotes: dict,
                  last_chance: bool) -> list[str]:
        """Open a trade, or record why not. A missing quote is retried until the last chance."""
        label, spec = self.strategies[strategy]

        def skip(reason: str, retry: bool = False) -> list[str]:
            if not retry or last_chance:
                self._record("PAPER_SKIP", strategy, {"day": today, "reason": reason})
            return [f"paper: {strategy} no trade, {reason}"]

        if any(t.strategy_id == strategy for t in self.open_trades()):
            return skip("already has an open trade")
        previous = next(d for n in range(1, 15) if self.session(d := today - timedelta(days=n)))
        state = self._state(today)
        if state is None or state.day != previous:
            return skip(f"end-of-day files for {previous} are missing", retry=True)
        if any(t.closed and t.strategy_id == strategy and t.closed > state.day
               for t in self.trades.values()):
            return skip("closed a trade after the last decision")
        proposal = propose(spec, replace(state, next_day=today))
        if not isinstance(proposal, Proposal):
            return skip(proposal)
        if self._must_leave(spec, proposal.expiry, today):
            return skip("no time to hold")

        q = proposal.lot_size
        found: list[Quote | None] = [quotes.get((proposal.expiry, g.option_type, g.strike))
                                     for g in proposal.legs]
        if not all(x and x.usable and x.volume >= MIN_CONTRACTS * q and x.size(g.side) >= q
                   for x, g in zip(found, proposal.legs)):
            return skip("a leg has no usable quote", retry=True)
        legs = tuple(replace(g, price=x.price(g.side)) for g, x in zip(proposal.legs, found))
        if extremes(list(legs))[1] <= 0:
            return skip("no possible profit at these quotes", retry=True)
        decision = self.risk.check(now, risk.Position(strategy, proposal.expiry, q, tuple(
            risk.Leg(g.side, g.option_type, g.strike, g.price) for g in legs)))
        if not decision.allowed:
            return skip("risk desk: " + "; ".join(decision.reasons))
        self._record("PAPER_OPEN", strategy, {"trade": {
            "id": f"{strategy}-{today:%Y%m%d}", "label": label, "decided": state.day,
            "opened": now.isoformat(), "expiry": proposal.expiry, "quantity": q,
            "legs": [(g.side, g.option_type, g.strike, g.price) for g in legs],
            "mids": [x.mid for x in found], "risk": decision.risk, "spec": asdict(spec),
            "charges": sum(order_charges(today, g.side, g.price, q) for g in legs)}})
        return [f"paper: opened {strategy}-{today:%Y%m%d} ({label})"]


def _position(t: Trade, quotes: dict) -> risk.Position:
    """An open trade valued at what closing it now would fetch."""
    marks = []
    for g in t.legs:
        q = quotes.get((t.expiry, g.option_type, g.strike))
        marks.append(q.price(-g.side) if q and q.closable(g.side) else None)
    return risk.Position(t.strategy_id, t.expiry, t.quantity, tuple(
        risk.Leg(g.side, g.option_type, g.strike, g.price) for g in t.legs), tuple(marks))
