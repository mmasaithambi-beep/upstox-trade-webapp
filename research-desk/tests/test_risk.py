"""Component 7. Every case is worked out by hand."""

import dataclasses
import math
import random
from datetime import date, datetime, timedelta

import pytest

from niftydesk.backtest.drill import replay
from niftydesk.core.clock import IST
from niftydesk.core.store import Store
from niftydesk.risk.desk import Leg, Position, RiskDesk, bet, position_risk

NOW = datetime(2026, 1, 5, 15, 30, tzinfo=IST)
EXPIRY = date(2026, 1, 13)


@pytest.fixture
def desk(tmp_path):
    with Store(":memory:", tmp_path) as store:
        yield RiskDesk(store)


def spread(width=100, credit=20.0, quantity=65, marks=(), name="s"):
    """Sell a 25000 put, buy one `width` lower. Worst case: (width - credit) x quantity."""
    return Position(name, EXPIRY, quantity, (
        Leg(-1, "PE", 25000, credit + 10), Leg(1, "PE", 25000 - width, 10.0)), marks)


def why(decision):
    return " | ".join(decision.reasons)


# --- risk of one position --------------------------------------------------------------

def test_risk_by_hand():
    assert position_risk(spread()) == pytest.approx(80 * 65 * 1.15 + 200)
    bought = Position("s", EXPIRY, 65, (Leg(1, "CE", 25000, 40.0),))
    assert position_risk(bought) == pytest.approx(40 * 65 * 1.15 + 200)
    naked_put = Position("s", EXPIRY, 65, (Leg(-1, "PE", 25000, 40.0),))
    assert position_risk(naked_put) == pytest.approx((25000 - 40) * 65 * 1.15 + 200)


def test_risk_covers_every_price():
    rng = random.Random(0)
    for _ in range(200):
        legs = tuple(Leg(rng.choice([-1, 1]), rng.choice(["CE", "PE"]), rng.randrange(100, 200, 5),
                         float(rng.randrange(1, 40))) for _ in range(rng.randint(1, 4)))
        risk = position_risk(Position("s", EXPIRY, 10, legs))
        losses = [-10 * sum(g.side * (max(0, x - g.strike if g.option_type == "CE" else g.strike - x)
                                      - g.price) for g in legs) for x in range(401)]
        assert risk >= max(losses)
        assert math.isinf(risk) == (losses[-1] > losses[-2])


@pytest.mark.parametrize("change", [
    {"quantity": 0}, {"quantity": -65}, {"quantity": 65.5}, {"quantity": True}, {"legs": ()},
    {"legs": (Leg(1, "CE", 25000, math.nan),)}, {"legs": (Leg(1, "CE", 25000, -5.0),)},
    {"legs": (Leg(2, "CE", 25000, 5.0),)}, {"legs": (Leg(1, "XX", 25000, 5.0),)},
    {"legs": (Leg(1, "CE", 25000, None),)}, {"legs": (Leg(-1, "CE", 25000, 50.0),)},
])
def test_unreadable_or_unlimited_orders_are_refused(desk, change):
    desk.observe(NOW, 500_000.0, [])
    d = desk.check(NOW, dataclasses.replace(spread(), **change))
    assert not d.allowed and "unlimited" in why(d)


# --- limits ---------------------------------------------------------------------------

def test_agreed_limits(desk):
    assert list(desk.limits().values()) == pytest.approx([10_000, 30_000, 10_000, 50_000])


def test_risk_per_trade(desk):
    desk.observe(NOW, 500_000.0, [])
    assert desk.check(NOW, spread()).allowed  # 6,180
    d = desk.check(NOW, spread(width=200))  # 180 x 65 x 1.15 + 200 = 13,655
    assert not d.allowed and "too risky alone: Rs 13,655" in why(d)


def test_total_risk_counts_open_and_just_allowed_trades(desk):
    fall = Position("d", EXPIRY, 65, (Leg(-1, "CE", 25000, 30.0), Leg(1, "CE", 25100, 10.0)),
                    (30.0, 10.0))
    held = [spread(marks=(30.0, 10.0)), fall, fall]  # 18,540
    desk.observe(NOW, 500_000.0, held)
    assert desk.check(NOW, spread()).allowed  # 24,720
    d = desk.check(NOW, spread())  # 30,900
    assert not d.allowed and "open risk" in why(d)
    desk.observe(NOW, 500_000.0, held)  # the allowed order was never filled
    assert desk.check(NOW, spread()).allowed


@pytest.mark.parametrize("legs, expected", [
    ([(-1, "PE", 25000), (1, "PE", 24900)], "up"), ([(1, "CE", 25000), (-1, "CE", 25100)], "up"),
    ([(-1, "CE", 25000), (1, "CE", 25100)], "down"), ([(1, "PE", 25000), (-1, "PE", 24900)], "down"),
    ([(-1, "PE", 24800), (1, "PE", 24700), (-1, "CE", 25200), (1, "CE", 25300)], "calm"),
    ([(1, "PE", 24800), (1, "CE", 25200)], "a big move"), ([(1, "CE", 25000)], "up"),
])
def test_what_a_position_needs_from_nifty(legs, expected):
    assert bet(Position("s", EXPIRY, 65, tuple(Leg(*g, 10.0) for g in legs))) == expected


def test_at_most_two_similar_bets(desk):
    desk.observe(NOW, 500_000.0, [spread(marks=(30.0, 10.0))])
    call_spread = Position("c", EXPIRY, 65, (Leg(1, "CE", 25000, 40.0), Leg(-1, "CE", 25100, 10.0)))
    assert desk.check(NOW, call_spread).allowed  # different options, same bet
    assert "same: up" in why(desk.check(NOW, spread()))
    fall = Position("d", EXPIRY, 65, (Leg(1, "PE", 25000, 40.0), Leg(-1, "PE", 24900, 10.0)))
    assert desk.check(NOW, fall).allowed


def test_daily_loss_blocks_the_rest_of_the_day_only(desk):
    desk.observe(NOW, 500_000.0, [])
    tomorrow = NOW + timedelta(days=1)
    desk.observe(tomorrow, 490_001.0, [])
    assert desk.check(tomorrow, spread()).allowed
    desk.observe(tomorrow, 490_000.0, [])
    desk.observe(tomorrow, 499_000.0, [])  # recovering does not lift it
    assert "lost Rs 10,000 or more today" in why(desk.check(tomorrow, spread()))
    after = NOW + timedelta(days=2)
    desk.observe(after, 499_000.0, [])
    assert desk.check(after, spread()).allowed


def test_open_losses_count_before_they_are_realised(desk):
    # Received 20 x 65 = 1,300; now costs 180 x 65 = 11,700 to close
    cash = 500_000.0 + 1300
    assert desk.observe(NOW, cash, [spread(marks=(200.0, 20.0))]) == pytest.approx(489_600)
    assert "today" in why(desk.check(NOW, spread()))


def test_drawdown_halts_until_reviewed(desk):
    desk.observe(NOW, 520_000.0, [])
    for i, equity in enumerate((511_000.0, 502_000.0, 493_000.0, 484_000.0, 475_000.0, 470_001.0), 1):
        desk.observe(NOW + timedelta(days=i), equity, [])
    assert not desk.halted()
    later = NOW + timedelta(days=7)
    desk.observe(later, 470_000.0, [])
    assert "below its peak" in desk.halted()
    much_later = NOW + timedelta(days=8)
    desk.observe(much_later, 530_000.0, [])  # recovery does not lift it either
    assert "halted" in why(desk.check(much_later, spread()))
    with pytest.raises(ValueError):
        desk.resume(much_later, "ok")
    desk.resume(much_later, "checked every losing trade")
    desk.observe(much_later, 530_000.0, [])
    assert desk.check(much_later, spread()).allowed


def test_after_a_review_the_peak_restarts(desk):
    desk.observe(NOW, 440_000.0, [])
    tomorrow = NOW + timedelta(days=1)
    desk.resume(tomorrow, "checked every losing trade")
    desk.observe(tomorrow, 435_000.0, [])
    assert desk.peak() == 440_000 and not desk.halted()
    desk.observe(tomorrow, 390_000.0, [])
    assert desk.halted()


def test_manual_halt_survives_a_restart(tmp_path):
    with Store(tmp_path / "d.duckdb", tmp_path) as store:
        RiskDesk(store).halt(NOW, "going on holiday")
    with Store(tmp_path / "d.duckdb", tmp_path) as store:
        desk = RiskDesk(store)
        desk.observe(NOW, 500_000.0, [])
        assert "going on holiday" in why(desk.check(NOW, spread()))


def test_a_restart_changes_nothing(tmp_path):
    rng = random.Random(4)
    with Store(":memory:", tmp_path) as store:
        desk, at = RiskDesk(store), NOW
        for _ in range(300):
            at += timedelta(hours=rng.choice([1, 5, 30]))
            if desk.halted():
                desk.resume(at, "checked every losing trade")
            desk.observe(at, 500_000.0 + rng.uniform(-60_000, 60_000), [])
            again = RiskDesk(store)
            day = at.date()
            assert (again.peak(), again.day_loss(day), again.halted()) == (
                desk.peak(), desk.day_loss(day), desk.halted())


# --- unknown means no --------------------------------------------------------------------

def test_no_trade_without_a_fresh_valuation(desk):
    assert "unknown" in why(desk.check(NOW, spread()))
    desk.observe(NOW, 500_000.0, [])
    assert "unknown" in why(desk.check(NOW + timedelta(minutes=16), spread()))


@pytest.mark.parametrize("marks", [(), (30.0,), (30.0, None), (30.0, math.nan), (30.0, -1.0)])
def test_an_unpriced_position_blocks_new_trades(desk, marks):
    desk.observe(NOW, 500_000.0, [])
    assert desk.observe(NOW, 500_000.0, [spread(marks=marks)]) is None
    assert "unknown" in why(desk.check(NOW, spread()))


def test_expired_options_are_refused(desk):
    late = NOW + timedelta(days=30)
    desk.observe(late, 500_000.0, [])
    assert "expired" in why(desk.check(late, spread()))


def test_every_decision_is_recorded_in_order(desk):
    desk.observe(NOW, 500_000.0, [])
    desk.check(NOW, spread())
    desk.check(NOW, spread(width=500))
    rows = desk._con.execute(
        "SELECT allowed FROM risk_events WHERE kind = 'decision' ORDER BY seq").fetchall()
    assert rows == [(True,), (False,)]
    with pytest.raises(ValueError, match="time order"):
        desk.observe(NOW - timedelta(days=1), 500_000.0, [])


# --- the drill's bookkeeping -----------------------------------------------------------------

def test_drill_money_adds_up(desk):
    days = [date(2024, 1, d) for d in (1, 2, 3)]
    legs = [[-1, "PE", 21000.0, 30.0, 12.0], [1, "PE", 20900.0, 10.0, 5.0]]
    t = {"entered": str(days[0]), "exited": str(days[2]), "expiry": "2024-01-11",
         "quantity": 50, "legs": legs, "net": 600.0}
    chain = {(date(2024, 1, 11), "PE"): {21000.0: 40.0, 20900.0: 15.0}}
    r = replay({"a": [t], "b": [t]}, {d: chain for d in days}, desk, review=False)
    assert (r["asked"], r["allowed"], r["end"]) == (2, 2, 501_200)
    # Fills 29.5 and 10.5; on day 2 each spread is worth -25 against -19 received
    assert r["low"] == pytest.approx(500_000 - 2 * 50 * 6)
