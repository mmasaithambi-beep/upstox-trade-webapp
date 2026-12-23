"""Collects live snapshots through one trading session, then stops.

Started once a day by the operating system's scheduler. It only reads quotes.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timedelta

from ..core.clock import IST, derivatives_session

# How long after the open to wait for a first tick before deciding it is a holiday.
HOLIDAY_WAIT = timedelta(minutes=15)


def collect(take_snapshot: Callable[[], tuple[bool, list[str]]], every_minutes: float = 5,
            now: Callable[[], datetime] = lambda: datetime.now(IST),
            sleep: Callable[[float], None] = time.sleep,
            log: Callable[[str], None] = print) -> int:
    """Call `take_snapshot` -> (market open?, lines) until the close.

    One failed snapshot (network down, database in use) is logged and the next one
    is still attempted. Returns how many snapshots were taken with the market open.
    """
    start, close = derivatives_session(now().date())
    taken = 0
    if now() < start:
        log(f"Waiting for the {start:%H:%M} IST open")
    while (current := now()) <= close:
        if current < start:
            sleep(min(60, (start - current).total_seconds()))
            continue
        try:
            is_open, lines = take_snapshot()
            taken += is_open
            log(f"{current:%H:%M:%S}  " + " | ".join(lines))
        except Exception as e:
            log(f"{current:%H:%M:%S}  skipped: {type(e).__name__}: {e}")
        else:
            if not is_open and not taken and current - start > HOLIDAY_WAIT:
                log("No ticks since the open: treating today as a holiday")
                break
        sleep(every_minutes * 60)
    log(f"Finished with {taken} snapshots")
    return taken
