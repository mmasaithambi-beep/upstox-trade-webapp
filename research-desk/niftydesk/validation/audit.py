"""Check a trade log against the stored market data, trade by trade.

Written separately from the backtest on purpose: a mistake there should show up here as a
disagreement. Only the dated charges and the slippage rule (`costs`) are shared.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date

import pandas as pd

from ..core.config import PAPER
from ..core.store import AsOfView
from ..costs.charges import expiry_charges, order_charges
from ..costs.slippage import fill_price

MIN_CONTRACTS = 100
KEYS = ["trade_date", "expiry", "strike", "option_type"]


def _day(text: str) -> date:
    return date.fromisoformat(text)


def _intrinsic(kind: str, strike: float, spot: float) -> float:
    return max(0.0, spot - strike if kind == "CE" else strike - spot)


def net_result(trade: dict, spot: float | None, slippage: float = 1.0) -> float:
    """Rupees after slippage and charges. `spot` is the settlement level, if it expired."""
    q, start, end = trade["quantity"], _day(trade["entered"]), _day(trade["exited"])
    cash = 0.0
    for side, kind, strike, paid, left in trade["legs"]:
        price = fill_price(side, paid, slippage)
        cash -= side * price * q + order_charges(start, side, price, q)
        if spot is None:
            price = fill_price(-side, left, slippage)
            cash += side * price * q - order_charges(end, -side, price, q)
        else:
            value = _intrinsic(kind, strike, spot)
            cash += side * value * q - expiry_charges(end, side, value, spot, q)
    return cash


class Auditor:
    """Holds only the market rows that the given trades refer to."""

    def __init__(self, view: AsOfView, trades: list[dict]):
        index = view.read("index_daily", name="NIFTY 50", columns=["trade_date", "close"])
        self.closes = {r.trade_date.date(): r.close for r in index.itertuples()}
        self.sessions = sorted(self.closes)
        self.position = {d: i for i, d in enumerate(self.sessions)}
        wanted = {(t[when], t["expiry"], float(leg[2]), leg[1])
                  for t in trades for leg in t["legs"] for when in ("decided", "entered", "exited")}
        self.rows: dict = {}
        if wanted:
            keys = pd.DataFrame(sorted(wanted), columns=KEYS)
            for name in ("trade_date", "expiry"):
                keys[name] = pd.to_datetime(keys[name])
            options = view.read("fo_daily", kind="OPT", columns=[
                *KEYS, "close", "settle", "contracts", "lot_size"])
            for name in ("trade_date", "expiry"):
                keys[name] = keys[name].astype(options[name].dtype)
            for r in options.merge(keys, on=KEYS).itertuples():
                self.rows[r.trade_date.date(), r.expiry.date(), r.strike, r.option_type] = r

    def settlement(self, trade: dict) -> float:
        """NSE's final settlement level where it is recorded, else the NIFTY close."""
        day, close = _day(trade["exited"]), self.closes[_day(trade["exited"])]
        for _, kind, strike, *_ in trade["legs"]:
            row = self.rows.get((day, _day(trade["expiry"]), float(strike), kind))
            if row is not None and abs(row.settle / close - 1) <= 0.02:
                return row.settle
        return close

    def net(self, trade: dict, slippage: float = 1.0) -> float:
        spot = self.settlement(trade) if trade["why"] == "expiry" else None
        return net_result(trade, spot, slippage)

    def problems(self, trades: list[dict], start: date, end: date) -> list[str]:
        """Everything wrong with one strategy's trades, all of which must lie in [start, end)."""
        found, free_from = [], date.min
        for t in trades:
            decided, entered, exited, expiry = (
                _day(t[k]) for k in ("decided", "entered", "exited", "expiry"))
            wrong = [text for bad, text in (
                (not start <= decided or not exited < end, "outside the allowed dates"),
                (self.position.get(entered, -9) != self.position.get(decided, -9) + 1,
                 "not entered in the session after the decision"),
                (not entered < exited <= expiry or exited not in self.position, "impossible exit"),
                (decided < free_from, "overlaps the previous trade"),
                (sum(g[0] for g in t["legs"] if g[1] == "CE") < 0, "unlimited loss"),
            ) if bad]
            wrong = wrong or self._price_problems(t, decided, entered, exited, expiry)
            found += [f"{t['entered']}: {text}" for text in wrong]
            free_from = exited
        return found

    def _price_problems(self, t, decided, entered, exited, expiry) -> list[str]:
        wrong, expired = [], t["why"] == "expiry"
        if expired and any(exited < d <= expiry for d in self.sessions):
            wrong.append("settled before the last session")
        spot = self.settlement(t) if expired else None
        for side, kind, strike, paid, left in t["legs"]:
            name = f"{strike:g} {kind}"
            before, at_entry, at_exit = (self.rows.get((d, expiry, float(strike), kind))
                                         for d in (decided, entered, exited))
            if before is None or before.contracts < MIN_CONTRACTS:
                wrong.append(f"{name} was not trading when chosen")
            elif before.lot_size != t["quantity"]:
                wrong.append(f"{name}: lot size is {before.lot_size}, not {t['quantity']}")
            if at_entry is None or at_entry.contracts < MIN_CONTRACTS or at_entry.close != paid:
                wrong.append(f"{name}: entry price not in the data")
            if expired:
                if abs(_intrinsic(kind, strike, spot) - left) > 0.005:
                    wrong.append(f"{name}: wrong settlement value")
            elif at_exit is None or at_exit.contracts < MIN_CONTRACTS or at_exit.close != left:
                wrong.append(f"{name}: exit price not in the data")
        # The payoff bends only at strikes, so the worst case is at one of them or at zero.
        entry = [(s, k, x, fill_price(s, p)) for s, k, x, p, _ in t["legs"]]
        worst = min(sum(s * (_intrinsic(k, x, level) - p) for s, k, x, p in entry)
                    for level in [0.0, *(e[2] for e in entry)]) * t["quantity"]
        if abs(-worst - t["risk"]) > 0.01:
            wrong.append(f"risk is {-worst:.2f}, not {t['risk']:.2f}")
        if -worst > PAPER.capital * PAPER.max_risk_per_trade:
            wrong.append("over the risk limit")
        net = net_result(t, spot)
        if abs(net - t["net"]) > 0.01:
            wrong.append(f"net is {net:.2f}, not {t['net']:.2f}")
        return wrong


def monthly_points(trades: list[dict], results: list[float], first: date, last: date) -> list[float]:
    """Result per unit for every month from `first` to `last`, by exit; quiet months are zero."""
    totals: dict = defaultdict(float)
    for t, net in zip(trades, results):
        totals[t["exited"][:7]] += net / t["quantity"]
    return [totals[str(m)] for m in pd.period_range(first, last, freq="M")]
