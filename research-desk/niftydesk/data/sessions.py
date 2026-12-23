"""Which days NSE trades, and when."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date, datetime

from ..core.clock import IST, derivatives_session
from ..core.http import ReadOnlyHttp


def exchange_calendar(http: ReadOnlyHttp) -> Callable[[date], tuple[datetime, datetime] | None]:
    """A function giving a day's NSE derivatives hours, or None when closed.

    From Upstox's public calendar, which knows holidays and special sessions. Holidays of the
    next year appear only once NSE has announced them.
    """
    known: dict[date, tuple[datetime, datetime] | None] = {}

    def hours(day: date) -> tuple[datetime, datetime] | None:
        if day not in known:
            f = http.get(f"https://api.upstox.com/v2/market/timings/{day}")
            if f.status != 200:
                raise ConnectionError(f"exchange calendar: HTTP {f.status}")
            known[day] = None
            for row in json.loads(f.content)["data"]:
                if row["exchange"] == "NFO":
                    start, end = (datetime.fromtimestamp(row[k] / 1000, IST)
                                  for k in ("start_time", "end_time"))
                    # It lists 15:45 on normal days; trading stops at 15:40.
                    known[day] = start, min(end, derivatives_session(day)[1])
        return known[day]

    return hours
