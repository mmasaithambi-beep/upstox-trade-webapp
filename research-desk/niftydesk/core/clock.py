"""Market time, and when each dataset actually became knowable.

Look-ahead bias usually enters through dates: a file *about* Tuesday is treated
as if it were known *during* Tuesday. Every stored row therefore carries
`available_at`, computed here.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
OPEN = time(9, 15)

# Equity derivatives closing time, by effective date (newest first).
# 3 Aug 2026: extended to 15:40 alongside the cash-market closing auction.
_DERIVATIVES_CLOSE = ((date(2026, 8, 3), time(15, 40)), (date.min, time(15, 30)))

# Earliest time we claim to know an end-of-day file, as an offset from midnight
# IST of its trade date. Each is later than publication times observed via the
# archive's Last-Modified header in Dec 2026 (19:05 and 23:20 IST).
_PUBLISHED = {
    "fo_bhavcopy": timedelta(hours=21),
    "participant_oi": timedelta(hours=21),
    "index_close": timedelta(hours=24),
}


def require_aware(ts: datetime) -> datetime:
    if ts.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return ts


def derivatives_session(day: date) -> tuple[datetime, datetime]:
    """Normal session hours. Holidays and special sessions come from component 1."""
    close = next(c for start, c in _DERIVATIVES_CLOSE if day >= start)
    return datetime.combine(day, OPEN, IST), datetime.combine(day, close, IST)


def available_at(dataset: str, trade_date: date, last_modified: datetime | None = None) -> datetime:
    """When an end-of-day file may first be used.

    Never earlier than the rule. A Last-Modified up to a week later is treated as
    a genuinely late file. Anything later is an archive re-upload (NSE re-stamped
    its 2023 files in 2025) and says nothing about original publication.
    """
    rule = datetime.combine(trade_date, time(), IST) + _PUBLISHED[dataset]
    if last_modified and rule < require_aware(last_modified) <= rule + timedelta(days=7):
        return last_modified.astimezone(IST)
    return rule
