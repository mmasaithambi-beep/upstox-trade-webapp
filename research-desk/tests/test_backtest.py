"""Component 5. Prices are invented; only the arithmetic and timing are under test."""

import dataclasses
from datetime import date, timedelta

import pytest

from niftydesk.backtest.engine import simulate
from niftydesk.backtest.run import summarise
from niftydesk.costs.charges import expiry_charges, order_charges
from niftydesk.costs.slippage import fill_price
from niftydesk.strategy.market import MarketState
from niftydesk.strategy.spec import StrategySpec

# Wednesday to the Thursday of the next week
DAYS = [date(2023, 3, d) for d in (1, 2, 3, 6, 7, 8, 9)]
EXPIRY = DAYS[-1]
SPREAD = {17000.0: 100.0, 16900.0: 70.0}  # sell 17000 PE, buy 16900 PE


def make(prices=None, spots=None):
    """A put spread market. `prices` replaces the chain on given days; None means untraded."""
    states, levels = [], {}
    for i, day in enumerate(DAYS):
        chain = {**SPREAD, **(prices or {}).get(day, {})}
        spot = (spots or {}).get(day, 17000.0)
        levels[day] = spot
        states.append(MarketState(
            day=day, next_day=DAYS[i + 1] if i + 1 < len(DAYS) else None, spot=17000.0, vix=15.0,
            futures=(), signals={}, lots={EXPIRY: 50},
            chain={(EXPIRY, "PE"): {k: v for k, v in chain.items() if v is not None}}))
    return states, {s.day: s.chain for s in states}, levels


def spec(**changes):
    return StrategySpec(**{**dict(template="bull_put_spread", min_days=8, distance=0.0, width=100,
                                  take_profit=None, stop_loss=None, exit_days=0, condition=None),
                           **changes})


def only(s, market, **kw):
    trades, _ = simulate(s, *market, max_risk=10_000, **kw)
    assert len(trades) == 1
    return trades[0]


# --- charges -----------------------------------------------------------------------

def test_charges_by_hand():
    # Sell 65 at 100 in May 2026: premium 6500
    serviced = 20 + 6500 * 0.0003553 + 6500 * 0.000001
    assert order_charges(date(2026, 5, 4), -1, 100, 65) == pytest.approx(
        serviced * 1.18 + 6500 * 0.0015)
    assert order_charges(date(2026, 5, 4), 1, 100, 65) == pytest.approx(
        serviced * 1.18 + 6500 * 0.00003)


@pytest.mark.parametrize("day, stt", [
    (date(2023, 3, 31), 0.0005), (date(2023, 4, 1), 0.000625), (date(2024, 9, 30), 0.000625),
    (date(2024, 10, 1), 0.001), (date(2026, 3, 31), 0.001), (date(2026, 4, 1), 0.0015)])
def test_stt_changes_on_the_right_day(day, stt):
    buy, sell = (order_charges(day, side, 100, 100) for side in (1, -1))
    assert sell - buy == pytest.approx(10_000 * (stt - 0.00003))


def test_expiry_charges():
    assert expiry_charges(date(2023, 3, 9), 1, 0, 17000, 50) == 0
    assert expiry_charges(date(2023, 3, 9), -1, 40, 17000, 50) == pytest.approx(23.6)
    assert expiry_charges(date(2023, 3, 9), 1, 40, 17000, 50) == pytest.approx(23.6 + 2000 * 0.00125)
    # Until September 2019 the tax was on the whole index value
    assert expiry_charges(date(2019, 8, 29), 1, 40, 11000, 75) == pytest.approx(
        23.6 + 11000 * 75 * 0.00125)


def test_fills_are_always_worse_than_recorded():
    assert fill_price(1, 100) == 101 and fill_price(-1, 100) == 99
    assert fill_price(1, 5) == 5.5 and fill_price(-1, 0.2) == 0
    assert fill_price(-1, 100, 2) == 98


# --- timing and results --------------------------------------------------------------

def test_a_full_trade_by_hand():
    t = only(spec(), make(spots={EXPIRY: 16950.0}))
    assert (t.decided, t.entered, t.exited, t.why) == (DAYS[0], DAYS[1], EXPIRY, "expiry")
    # Received 30 at recorded prices, 99 - 70.7 = 28.3 at the fills; pays 50 at expiry
    assert t.gross == pytest.approx((30 - 50) * 50)
    assert t.slippage == pytest.approx(1.7 * 50)
    charges = (order_charges(DAYS[1], -1, 99, 50) + order_charges(DAYS[1], 1, 70.7, 50)
               + expiry_charges(EXPIRY, -1, 50, 16950, 50))
    assert t.charges == pytest.approx(charges)
    assert t.net == pytest.approx((28.3 - 50) * 50 - charges)
    assert t.risk == pytest.approx((100 - 28.3) * 50)


def test_entry_uses_the_next_close_not_the_one_that_decided():
    t = only(spec(), make({DAYS[0]: {17000.0: 150.0}}))
    assert [leg[3] for leg in t.legs] == [100.0, 70.0]


def test_target_seen_at_one_close_is_filled_at_the_next():
    cheap, back = {17000.0: 20.0, 16900.0: 10.0}, {17000.0: 60.0, 16900.0: 40.0}
    t = only(spec(take_profit=0.5), make({DAYS[2]: cheap, DAYS[3]: back}))
    assert (t.exited, t.why) == (DAYS[3], "target")
    assert [leg[4] for leg in t.legs] == [60.0, 40.0]


def test_stop_loss():
    bad = {17000.0: 200.0, 16900.0: 130.0}
    t = only(spec(stop_loss=0.5), make({d: bad for d in DAYS[2:5]}))
    assert (t.exited, t.why) == (DAYS[3], "stop")


def test_early_exit_leaves_on_the_last_allowed_session():
    t = only(spec(exit_days=1), make())
    assert (t.exited, t.why) == (DAYS[5], "time")
    # Two days before a Thursday is Tuesday; five before is Saturday, so Friday
    assert only(spec(exit_days=5), make()).exited == DAYS[2]


def test_no_entry_or_exit_in_an_option_that_did_not_trade():
    trades, skipped = simulate(spec(), *make({DAYS[1]: {16900.0: None}}), max_risk=10_000)
    assert not trades and skipped["a leg did not trade on entry day"] == 1
    dead = {d: {16900.0: None} for d in DAYS[2:]}
    t = only(spec(exit_days=1), make(dead))
    assert t.why == "expiry"


def test_risk_limit_and_unfinished_trades_are_refused():
    _, skipped = simulate(spec(), *make(), max_risk=1000)
    assert skipped["over the risk limit"] == 1
    states, chains, levels = make()
    del levels[EXPIRY]
    trades, skipped = simulate(spec(), states[:-1], chains, levels, max_risk=10_000)
    assert not trades and skipped["outcome not in the data"] >= 1


def test_expiry_moved_by_a_late_holiday_settles_the_session_before():
    states, chains, levels = make(spots={DAYS[-2]: 16950.0})
    del chains[EXPIRY]
    del levels[EXPIRY]
    levels[EXPIRY + timedelta(days=1)] = 15000.0
    t = only(spec(), (states[:-1], chains, levels))
    assert t.exited == DAYS[-2] and t.gross == pytest.approx(-1000)


def test_a_late_file_blocks_decisions_but_not_exits():
    states, chains, levels = make()
    t = only(spec(exit_days=1), ([s for s in states if s.day != DAYS[5]], chains, levels))
    assert (t.exited, t.why) == (DAYS[5], "time")
    trades, _ = simulate(spec(), states[1:], chains, levels, max_risk=10_000)
    assert all(t.decided != DAYS[0] for t in trades)


def test_changing_the_future_does_not_change_an_earlier_exit():
    cheap = {17000.0: 20.0, 16900.0: 10.0}
    base = only(spec(take_profit=0.5), make({DAYS[2]: cheap}))
    changed = only(spec(take_profit=0.5), make({DAYS[2]: cheap, DAYS[4]: {17000.0: 900.0}},
                                               {EXPIRY: 10000.0}))
    assert base == changed


def test_loss_never_exceeds_the_stated_risk_plus_charges():
    for spot in range(16000, 18000, 37):
        t = only(spec(), make(spots={EXPIRY: float(spot)}))
        assert t.net >= -t.risk - t.charges - 1e-6
        assert t.net == pytest.approx(t.gross - t.slippage - t.charges)


def test_summary():
    t = only(spec(), make())
    trades = [dataclasses.replace(t, net=x, quantity=50) for x in (100, -300, 50)]
    s = summarise(trades)
    assert (s["net"], s["drawdown"], s["wins"], s["worst_trade"]) == (-150, 300, 2, -300)
    assert s["points_per_trade"] == -1 and s["t"] == pytest.approx(-0.40, abs=0.01) and s["years"] == {"2023": -150}
    assert summarise([]) == {"trades": 0}
