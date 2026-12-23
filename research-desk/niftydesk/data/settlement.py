"""The index level options settle against at expiry."""

from __future__ import annotations

from datetime import date

from ..core.store import AsOfView


def settlement_levels(view: AsOfView, since: date | None = None) -> dict[date, float]:
    """One level for every session.

    On expiry day NSE's settlement column holds this level, but not in 2019 and on some
    days in 2020. The NIFTY close is used wherever the two are more than 2% apart.
    """
    index = view.read("index_daily", since=since, name="NIFTY 50", columns=["trade_date", "close"])
    levels = {r.trade_date.date(): float(r.close) for r in index.itertuples()}
    options = view.read("fo_daily", since=since, kind="OPT",
                        columns=["trade_date", "expiry", "settle"])
    final = options[options["trade_date"] == options["expiry"]].groupby("trade_date")["settle"].median()
    for day, settle in final.items():
        close = levels.get(day.date())
        if close and abs(settle / close - 1) <= 0.02:
            levels[day.date()] = float(settle)
    return levels
