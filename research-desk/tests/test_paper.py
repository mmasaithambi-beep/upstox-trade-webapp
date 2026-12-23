"""Component 8. A small invented market; only the paper trader's behaviour is under test."""

import json
from datetime import date, datetime, time, timedelta

import pytest

from niftydesk.core.clock import IST
from niftydesk.core.experiments import Ledger
from niftydesk.core.http import Fetched
from niftydesk.core.store import Store
from niftydesk.costs.charges import expiry_charges, order_charges
from niftydesk.data.live import Quote, latest_quotes
from niftydesk.data.schema import create_tables
from niftydesk.data.sessions import exchange_calendar
from niftydesk.paper.desk import PaperDesk
from niftydesk.strategy.market import MarketState
from niftydesk.strategy.spec import StrategySpec

# Wednesday to the Thursday of the next week; Monday 6 March is a holiday
DAYS = [date(2023, 3, d) for d in (1, 2, 3, 7, 8, 9, 10)]
EXPIRY = date(2023, 3, 9)
LEGS = ((EXPIRY, "PE", 17000.0), (EXPIRY, "PE", 16900.0))


def calendar(day):
    if day in DAYS or (not DAYS[0] <= day <= DAYS[-1] and day.weekday() < 5):
        return (datetime.combine(day, time(9, 15), IST), datetime.combine(day, time(15, 30), IST))
    return None


def quote(bid, ask, size=5000):
    return Quote(bid, size, ask, size, 10**6)


class World:
    """A put spread for sale. Tests change `book`, `states` and `levels`."""

    def __init__(self, store, **changes):
        self.store = store
        self.spec = StrategySpec(**{**dict(
            template="bull_put_spread", min_days=7, distance=0.0, width=100, take_profit=None,
            stop_loss=None, exit_days=0, condition=None), **changes})
        store.con.execute("CREATE TABLE strategies (idea VARCHAR, spec VARCHAR, usable BOOLEAN, "
                          "strategy_id VARCHAR)")
        store.con.execute("INSERT INTO strategies VALUES ('demo', ?, true, ?)",
                          [self.spec.to_json(), self.spec.id])
        self.book = {LEGS[0]: quote(99, 101), LEGS[1]: quote(69, 71)}
        self.states = {b: self.state(a) for a, b in zip(DAYS, DAYS[1:])}
        self.levels = {}

    def state(self, day):
        return MarketState(day=day, next_day=None, spot=17000.0, vix=15.0, futures=(), signals={},
                           lots={EXPIRY: 50}, chain={(EXPIRY, "PE"): {17000.0: 100.0, 16900.0: 70.0}})

    def desk(self):
        return PaperDesk(self.store, calendar, (self.spec.id,), lambda now: self.book,
                         self.states.get, lambda since, now: self.levels)

    def step(self, day, hour=15, minute=10):
        """A fresh desk each time, as after a restart."""
        desk = self.desk()
        lines = desk.step(datetime.combine(day, time(hour, minute), IST))
        return desk, lines


@pytest.fixture
def store(tmp_path):
    with Store(":memory:", tmp_path) as s:
        yield s


def test_a_full_trade_by_hand(store):
    w = World(store)
    desk, _ = w.step(DAYS[1])
    t, = desk.trades.values()
    assert (t.label, t.decided, t.expiry, t.quantity) == ("unproven", DAYS[0], EXPIRY, 50)
    assert [g.price for g in t.legs] == [99, 71]  # sold at the bid, bought at the ask
    paid = order_charges(DAYS[1], -1, 99, 50) + order_charges(DAYS[1], 1, 71, 50)
    assert desk.cash() == pytest.approx(500_000 + 28 * 50 - paid)

    w.levels = {DAYS[4]: 17100.0}  # expiry day's level is not published yet
    assert w.step(DAYS[5])[0].open_trades()
    w.levels = {EXPIRY: 16960.0}
    desk, _ = w.step(DAYS[6], 9, 20)
    t, = desk.trades.values()
    owed = expiry_charges(EXPIRY, -1, 40, 16960, 50)
    assert (t.closed, t.why) == (EXPIRY, "expiry")
    assert t.net == pytest.approx((28 - 40) * 50 - paid - owed)
    assert desk.cash() == pytest.approx(500_000 + t.net)
    assert Ledger(store).verify() == []


def test_trades_only_in_the_closing_window(store):
    w = World(store)
    assert not w.step(DAYS[1], 11)[0].trades
    assert not w.step(date(2023, 3, 6))[0].trades  # holiday
    assert not w.step(DAYS[1], 15, 31)[0].trades
    assert w.step(DAYS[1], 15, 0)[0].trades


def test_one_attempt_a_day_and_one_position(store):
    w = World(store)
    w.step(DAYS[1])
    desk, lines = w.step(DAYS[1], 15, 15)
    assert len(desk.trades) == 1 and lines == []
    desk, _ = w.step(DAYS[2])
    assert desk.done[w.spec.id, DAYS[2]] == "already has an open trade"


def test_a_target_is_acted_on_at_the_next_session(store):
    w = World(store, take_profit=0.5)
    w.step(DAYS[1])
    w.book = {LEGS[0]: quote(20, 21), LEGS[1]: quote(10, 11)}
    desk, _ = w.step(DAYS[2])
    t, = desk.trades.values()
    assert t.why == "target" and not t.closed
    assert w.step(DAYS[2], 15, 20)[0].open_trades()  # not later the same day either
    w.book = {LEGS[0]: quote(59, 61), LEGS[1]: quote(39, 41)}
    desk, _ = w.step(DAYS[3])
    t, = desk.trades.values()
    assert (t.closed, t.why, t.out) == (DAYS[3], "target", (61, 39))
    charges = t.charges + order_charges(DAYS[3], 1, 61, 50) + order_charges(DAYS[3], -1, 39, 50)
    assert t.net == pytest.approx((28 - 22) * 50 - charges)


def test_a_stop(store):
    w = World(store, stop_loss=0.5)
    w.step(DAYS[1])
    w.book = {LEGS[0]: quote(199, 201), LEGS[1]: quote(129, 131)}
    w.step(DAYS[2])
    assert next(iter(w.step(DAYS[3])[0].trades.values())).why == "stop"


def test_leaving_early_allows_for_holidays(store):
    w = World(store, exit_days=3)
    w.step(DAYS[1])
    # Three days before Thursday is Monday, a holiday, so it must leave on Friday
    t, = w.step(DAYS[2])[0].trades.values()
    assert (t.closed, t.why) == (DAYS[2], "time")


@pytest.mark.parametrize("bad", [None, quote(0, 71), quote(72, 71), quote(69, 71, size=10),
                                 Quote(69, 5000, 71, 5000, 100)])
def test_no_trade_without_a_real_quote(store, bad):
    w = World(store)
    w.book[LEGS[1]] = bad
    desk, _ = w.step(DAYS[1])
    assert not desk.trades and not desk.done  # still trying
    desk, _ = w.step(DAYS[1], 15, 26)
    assert desk.done[w.spec.id, DAYS[1]] == "a leg has no usable quote"


def test_a_late_quote_is_retried(store):
    w = World(store)
    good, w.book[LEGS[1]] = w.book[LEGS[1]], None
    w.step(DAYS[1])
    w.book[LEGS[1]] = good
    assert w.step(DAYS[1], 15, 15)[0].trades


def test_an_exit_waits_for_quotes_but_gives_up_worthless_options(store):
    w = World(store, exit_days=1)
    w.step(DAYS[1])
    w.book = {LEGS[0]: None, LEGS[1]: quote(1, 2)}
    desk, lines = w.step(DAYS[4])
    assert desk.open_trades() and "waits" in lines[0]
    w.book = {LEGS[0]: quote(1, 2), LEGS[1]: Quote(0, 0, 0.05, 5000, 0)}
    t, = w.step(DAYS[4], 15, 15)[0].trades.values()
    assert t.out == (2, 0)


def test_old_daily_files_block_new_trades(store):
    w = World(store)
    w.states[DAYS[2]] = w.state(DAYS[0])
    desk, _ = w.step(DAYS[2], 15, 26)
    assert "end-of-day files for 2023-03-02 are missing" in desk.done[w.spec.id, DAYS[2]]


def test_the_risk_desk_has_the_last_word(store):
    w = World(store)
    w.desk().risk.halt(datetime.combine(DAYS[0], time(12), IST), "on holiday")
    desk, _ = w.step(DAYS[1])
    assert not desk.trades and "on holiday" in desk.done[w.spec.id, DAYS[1]]


def test_only_agreed_or_validated_strategies_are_followed(store):
    w = World(store)
    assert PaperDesk(store, calendar, ()).strategies == {}
    store.con.execute("CREATE TABLE verdicts (strategy_id VARCHAR, stage VARCHAR, passed BOOLEAN)")
    store.con.execute("INSERT INTO verdicts VALUES (?, 'before holdout', true)", [w.spec.id])
    assert PaperDesk(store, calendar, ()).strategies == {}
    store.con.execute("INSERT INTO verdicts VALUES (?, 'holdout', true)", [w.spec.id])
    assert PaperDesk(store, calendar, ()).strategies[w.spec.id][0] == "validated"


def test_a_failed_step_leaves_nothing_behind(store, monkeypatch):
    w = World(store)
    desk = w.desk()
    monkeypatch.setattr(desk.risk, "check", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        desk.step(datetime.combine(DAYS[1], time(15, 10), IST))
    assert store.con.execute("SELECT count(*) FROM risk_events").fetchone() == (0,)
    assert w.step(DAYS[1])[0].trades


def test_altering_a_paper_trade_is_detected(store):
    w = World(store)
    w.step(DAYS[1])
    store.con.execute("UPDATE experiment_events SET payload = replace(payload, '99', '95')")
    assert Ledger(store).verify()


# --- live quotes and the calendar ------------------------------------------------------------

def test_only_fresh_quotes_from_an_open_market_count(store):
    create_tables(store)
    now = datetime(2026, 12, 24, 15, 20, tzinfo=IST)
    for minutes, is_open, bid in ((30, True, 1.0), (3, True, 2.0), (1, True, 3.0), (0, False, 4.0)):
        store.con.execute(
            "INSERT INTO option_chain BY NAME SELECT ? snapshot_at, ? market_open, ? expiry, "
            "25000 strike, 'CE' option_type, ? bid, 65 bid_qty, 5.0 ask, 65 ask_qty, "
            "100 volume_units, ? available_at, 'x' source_sha256",
            [now - timedelta(minutes=minutes), is_open, date(2026, 12, 29), bid, now])
    quotes = latest_quotes(store, now)
    assert quotes == {(date(2026, 12, 29), "CE", 25000.0): Quote(3.0, 65, 5.0, 65, 100)}
    assert latest_quotes(store, now + timedelta(minutes=10)) == {}


def test_exchange_calendar():
    class Http:
        calls = 0

        def get(self, url):
            Http.calls += 1
            ms = lambda h, m: int(datetime(2026, 12, 24, h, m, tzinfo=IST).timestamp() * 1000)
            rows = [] if "12-25" in url else [
                {"exchange": "MCX", "start_time": ms(9, 0), "end_time": ms(23, 55)},
                {"exchange": "NFO", "start_time": ms(9, 15), "end_time": ms(15, 45)}]
            return Fetched(url, 200, json.dumps({"data": rows}).encode(), datetime.now(IST), None)

    hours = exchange_calendar(Http())
    start, end = hours(date(2026, 12, 24))
    assert (start.hour, start.minute, end.hour, end.minute) == (9, 15, 15, 40)
    assert hours(date(2026, 12, 25)) is None
    hours(date(2026, 12, 25))
    assert Http.calls == 2
