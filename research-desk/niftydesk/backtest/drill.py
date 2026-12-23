"""A stress drill for the risk desk: send it every backtested trade of every strategy.

This is not a portfolio anyone should hold. It checks that the gatekeeper holds its limits
through real markets, including March 2020. Uses only data before the holdout.
"""

from __future__ import annotations

import tempfile
from collections import Counter, defaultdict
from datetime import date, datetime, time
from pathlib import Path

from ..core.clock import HOLDOUT_START, IST
from ..core.store import Store
from ..costs.slippage import fill_price
from ..risk.desk import Leg, Position, RiskDesk, position_risk
from ..strategy.market import traded_prices

CLOSE = time(15, 30)


def replay(trades: dict[str, list[dict]], prices, desk: RiskDesk, review: bool) -> dict:
    """Run trades through `desk` day by day. `review`: resume the morning after each halt."""
    entries, days = defaultdict(list), set()
    for strategy, log in trades.items():
        for t in log:
            entries[date.fromisoformat(t["entered"])].append((strategy, t))
            days.add(date.fromisoformat(t["exited"]))
    cash, held = desk.account.capital, []  # held: (trade, position)
    out = {"asked": 0, "allowed": 0, "refused": Counter(), "halts": [], "worst_trade": 0.0,
           "most_open_risk": 0.0, "worst_day": 0.0, "low": cash, "unpriced_days": 0}
    previous = cash
    for day in sorted(d for d in {*entries, *days, *prices} if d < HOLDOUT_START):
        at = datetime.combine(day, CLOSE, IST)
        if desk.halted() and review:
            desk.resume(at.replace(hour=9), "drill: reviewed and resumed")
        still = []
        for t, p in held:
            if t["exited"] != str(day):
                still.append((t, p))
                continue
            cash += t["net"] + _paid_in(p)
            out["worst_trade"] = min(out["worst_trade"], t["net"])
        chain = prices.get(day, {})
        held = [(t, Position(p.strategy_id, p.expiry, p.quantity, p.legs, tuple(
            chain.get((p.expiry, g.option_type), {}).get(g.strike) for g in p.legs)))
            for t, p in still]
        was_halted = desk.halted()
        equity = desk.observe(at, cash, [p for _, p in held])
        if equity is None:
            out["unpriced_days"] += 1
        else:
            out["low"] = min(out["low"], equity)
            out["worst_day"] = min(out["worst_day"], equity - previous)
            previous = equity
        if desk.halted() and not was_halted:
            out["halts"].append(str(day))
        for strategy, t in entries[day]:
            order = Position(strategy, date.fromisoformat(t["expiry"]), t["quantity"], tuple(
                Leg(side, kind, strike, fill_price(side, paid))
                for side, kind, strike, paid, _ in t["legs"]))
            decision = desk.check(at, order)
            out["asked"] += 1
            if decision.allowed:
                out["allowed"] += 1
                cash -= _paid_in(order)
                held.append((t, order))
            out["refused"].update(r.split(":")[0].split(" Rs ")[0] for r in decision.reasons)
        out["most_open_risk"] = max(out["most_open_risk"], sum(position_risk(p) for _, p in held))
    out["end"] = previous
    return out


def _paid_in(p: Position) -> float:
    return p.quantity * sum(g.side * g.price for g in p.legs)


def drill(store: Store, trades: dict[str, list[dict]]) -> list[tuple[str, dict]]:
    """Two runs in a throwaway database: halts kept, and halts lifted the next morning."""
    prices = traded_prices(store.as_of(datetime.combine(HOLDOUT_START, time(), IST)))
    results = []
    for title, review in (("halts stay in force", False), ("every halt lifted next day", True)):
        with tempfile.TemporaryDirectory() as folder, Store(":memory:", Path(folder)) as scratch:
            # Thousands of tiny queries: one thread and one transaction are far quicker.
            desk = RiskDesk(scratch)
            scratch.con.execute("SET threads = 1")
            scratch.con.execute("BEGIN")
            results.append((title, replay(trades, prices, desk, review)))
    return results
