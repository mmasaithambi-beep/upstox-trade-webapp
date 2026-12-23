from datetime import datetime, timedelta

from niftydesk.core.clock import IST
from niftydesk.data.collector import collect


class Clock:
    def __init__(self, hour, minute):
        self.t = datetime(2026, 12, 24, hour, minute, tzinfo=IST)

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += timedelta(seconds=seconds)


def run(clock, take):
    lines = []
    return collect(take, 5, clock.now, clock.sleep, lines.append), lines


def test_waits_for_the_open_and_stops_at_the_close():
    clock, times = Clock(9, 5), []
    taken, _ = run(clock, lambda: (times.append(clock.now()) or True, ["ok"]))
    assert f"{times[0]:%H:%M}" == "09:15" and f"{times[-1]:%H:%M}" == "15:40"
    assert taken == len(times) == 78


def test_a_failed_snapshot_does_not_stop_collection():
    calls = iter(range(1000))

    def take():
        if next(calls) == 3:
            raise ConnectionError("network down")
        return True, ["ok"]

    taken, lines = run(Clock(9, 15), take)
    assert taken == 77 and any("network down" in line for line in lines)


def test_gives_up_on_holidays_and_after_hours():
    clock = Clock(9, 15)
    assert run(clock, lambda: (False, ["no bars"]))[0] == 0
    assert clock.now().hour == 9
    assert run(Clock(19, 0), lambda: 1 / 0)[0] == 0
