"""The market as known on the morning of a session: the input to every strategy."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

import numpy as np
import pandas as pd

from ..anomaly.detect import detect
from ..core.clock import IST, OPEN
from ..core.store import AsOfView

MIN_CONTRACTS = 100  # an option must have traded this many contracts to be considered
VIX_DAYS, TREND_DAYS = 252, 50

# (expiry, option type) -> {strike: close}, only options that really traded
Chain = dict[tuple[date, str], dict[float, float]]


@dataclass(frozen=True)
class MarketState:
    day: date  # last completed session
    next_day: date | None  # session the decision is for; None when it has not happened yet
    spot: float
    vix: float
    futures: tuple[tuple[date, float], ...]  # (expiry, close)
    signals: dict[str, float]
    lots: dict[date, int]
    chain: Chain = field(repr=False)

    def forward(self, expiry: date) -> float:
        """NIFTY's expected level at `expiry`, from the futures premium."""
        for future_expiry, price in self.futures:
            if future_expiry >= expiry and future_expiry > self.day:
                share = (expiry - self.day).days / (future_expiry - self.day).days
                return self.spot * (price / self.spot) ** share
        return self.spot

    def expected_move(self, expiry: date) -> float:
        """One standard deviation in points, as implied by India VIX."""
        return self.spot * self.vix / 100 * np.sqrt((expiry - self.day).days / 365)


def market_states(view: AsOfView, since: date | None = None) -> list[MarketState]:
    """One state per completed session in `view`, oldest first.

    A day is left out if any of its files became public only after the next session
    opened, because no decision could have used it.
    """
    index = view.read("index_daily").set_index("trade_date").sort_index()
    nifty, vix = (index[index["name"] == n] for n in ("NIFTY 50", "INDIA VIX"))
    rank = vix["close"].rolling(VIX_DAYS).apply(lambda x: (x[:-1] < x[-1]).mean(), raw=True)
    trend = 100 * (nifty["close"] / nifty["close"].rolling(TREND_DAYS).mean() - 1)
    scores = detect(view)

    options = view.read("fo_daily", since=since, kind="OPT", columns=[
        "trade_date", "expiry", "strike", "option_type", "close", "contracts", "lot_size",
        "available_at"])
    futures = view.read("fo_daily", since=since, kind="FUT",
                        columns=["trade_date", "expiry", "close"])
    file_known = options.groupby("trade_date")["available_at"].max()
    options = options[options["contracts"] >= MIN_CONTRACTS]
    by_day = dict(tuple(options.groupby("trade_date")))
    futures_by_day = dict(tuple(futures.sort_values("expiry").groupby("trade_date")))

    days = list(nifty.index)
    following = dict(zip(days, [*days[1:], None]))
    signals: dict[pd.Timestamp, dict[str, float]] = {}
    for s in scores.itertuples():
        nxt = following.get(s.trade_date)
        if nxt is None or s.available_at <= _open(nxt):
            signals.setdefault(s.trade_date, {})[s.feature] = s.score

    states = []
    for day in days:
        nxt, chain_rows = following[day], by_day.get(day)
        if chain_rows is None or day not in futures_by_day or day not in vix.index:
            continue
        known = max(nifty["available_at"][day], file_known[day])
        if nxt is not None and known > _open(nxt):
            continue
        extra = {name: float(series[day]) for name, series in
                 (("vix_rank", rank), ("trend", trend)) if not np.isnan(series[day])}
        lots = chain_rows.dropna(subset=["lot_size"]).groupby("expiry")["lot_size"].first()
        states.append(MarketState(
            day=day.date(), next_day=nxt.date() if nxt is not None else None,
            spot=float(nifty["close"][day]), vix=float(vix["close"][day]),
            futures=tuple((f.expiry.date(), f.close) for f in futures_by_day[day].itertuples()),
            signals={**signals.get(day, {}), **extra},
            lots={e.date(): int(n) for e, n in lots.items()}, chain=_chain(chain_rows)))
    return states


def traded_prices(view: AsOfView) -> dict[date, Chain]:
    """Every session's closing prices, for replaying trades and never for deciding them.

    Includes sessions whose FILE came out too late to decide from: the prices themselves
    were on screen during the session, so a trade could still be entered or closed.
    """
    options = view.read("fo_daily", kind="OPT", columns=[
        "trade_date", "expiry", "strike", "option_type", "close", "contracts"])
    options = options[options["contracts"] >= MIN_CONTRACTS]
    return {day.date(): _chain(rows) for day, rows in options.groupby("trade_date")}


def _chain(rows: pd.DataFrame) -> Chain:
    return {(expiry.date(), kind): dict(zip(g["strike"], g["close"]))
            for (expiry, kind), g in rows.groupby(["expiry", "option_type"])}


def _open(day: pd.Timestamp) -> datetime:
    return datetime.combine(day.date(), OPEN, IST)
