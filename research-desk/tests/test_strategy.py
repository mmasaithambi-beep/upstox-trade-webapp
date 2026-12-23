"""Component 4. Prices are invented; only the logic is under test."""

import dataclasses
import json
import math
import random
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from niftydesk.core.clock import HOLDOUT_START, IST, available_at
from niftydesk.core.http import Fetched
from niftydesk.data.ingest import append
from niftydesk.data.schema import create_tables
from niftydesk.strategy.build import Proposal, propose
from niftydesk.strategy.generate import IDEAS, _choices, candidates, generate, screen, stored
from niftydesk.strategy.market import MarketState, market_states
from niftydesk.strategy.payoff import Leg, extremes, net_premium
from niftydesk.strategy.spec import TEMPLATES, Condition, StrategySpec

DAY, NEXT, EXPIRY = date(2023, 3, 1), date(2023, 3, 2), date(2023, 3, 9)


def spec(**changes):
    return StrategySpec(**{**dict(template="iron_condor", min_days=7, distance=1.0, width=100,
                                  take_profit=None, stop_loss=None, exit_days=0), **changes})


def state(**changes):
    def price(kind, strike):
        gap = strike - 17000 if kind == "CE" else 17000 - strike
        return round(150 * math.exp(-gap / 300), 2) if gap > 0 else round(150 - gap, 2)

    chain = {(EXPIRY, kind): {float(k): price(kind, k) for k in range(16000, 18050, 50)}
             for kind in ("CE", "PE")}
    return MarketState(**{**dict(
        day=DAY, next_day=NEXT, spot=17000.0, vix=15.0, futures=((date(2023, 3, 30), 17000.0),),
        signals={}, lots={EXPIRY: 50}, chain=chain), **changes})


# --- payoff -------------------------------------------------------------------

def test_condor_payoff_by_hand():
    legs = [Leg(-1, "PE", 16800, EXPIRY, 40), Leg(1, "PE", 16700, EXPIRY, 25),
            Leg(-1, "CE", 17200, EXPIRY, 40), Leg(1, "CE", 17300, EXPIRY, 25)]
    assert net_premium(legs) == 30
    assert extremes(legs) == (-70, 30)


def test_unlimited_loss_is_recognised():
    assert extremes([Leg(-1, "CE", 17000, EXPIRY, 100)]) == (-math.inf, 100)
    assert extremes([Leg(1, "CE", 17000, EXPIRY, 100)]) == (-100, math.inf)
    assert extremes([Leg(-1, "PE", 17000, EXPIRY, 100)]) == (-16900, 100)


def test_extremes_agree_with_checking_every_price():
    rng = random.Random(0)
    for _ in range(200):
        legs = [Leg(rng.choice([-1, 1]), rng.choice(["CE", "PE"]), rng.randrange(100, 200, 5),
                    EXPIRY, rng.randrange(1, 40)) for _ in range(rng.randint(1, 4))]
        results = [net_premium(legs) + sum(x.value_at_expiry(p) for x in legs) for p in range(401)]
        worst, best = extremes(legs)
        assert min(results) == worst or worst == -math.inf and results[-1] < results[-2]
        assert max(results) == best or best == math.inf and results[-1] > results[-2]


def test_every_generated_strategy_has_a_capped_loss():
    for idea in IDEAS:
        for s in _choices(idea):
            s = dataclasses.replace(s, min_days=min(s.min_days, 7), condition=None)
            p = propose(s, state())
            assert isinstance(p, Proposal), (s, p)
            assert -math.inf < p.worst_case < 0 < p.best_case
            if s.width:
                assert p.worst_case >= -s.width * p.lot_size


# --- strategy records ------------------------------------------------------------

def test_specs_survive_storage_and_have_stable_ids():
    s = spec(condition=Condition("vix_rank", ">=", 0.7))
    assert StrategySpec.from_dict(json.loads(s.to_json())) == s
    assert s.id == spec(condition=Condition("vix_rank", ">=", 0.7)).id != spec().id


@pytest.mark.parametrize("changes", [
    {"template": "naked_call"}, {"width": 75}, {"width": None}, {"distance": 9},
    {"distance": float("nan")}, {"min_days": 0}, {"exit_days": 7}, {"stop_loss": 1.5},
    {"template": "long_strangle"},  # takes no width
])
def test_invalid_strategies_are_refused(changes):
    with pytest.raises(ValueError):
        spec(**changes)


def test_unknown_fields_and_signals_are_refused():
    data = json.loads(spec().to_json())
    with pytest.raises(ValueError):
        StrategySpec.from_dict({**data, "code": "import os"})
    with pytest.raises(ValueError):
        StrategySpec.from_dict({**data, "condition": {"signal": "news", "op": ">=", "level": 0}})


# --- choosing contracts ------------------------------------------------------------

def test_condor_strikes_follow_the_expected_move():
    p = propose(spec(), state())
    # 17000 x 15% x sqrt(8/365) = 377.5 points
    assert [leg.strike for leg in p.legs] == [16600, 16500, 17400, 17500]
    assert [leg.side for leg in p.legs] == [-1, 1, -1, 1]
    assert p.premium == pytest.approx(net_premium(list(p.legs)) * 50)


def test_futures_premium_shifts_the_strikes():
    s = state(futures=((EXPIRY, 17200.0),))
    assert s.forward(EXPIRY) == pytest.approx(17200)
    assert propose(spec(), s).legs[0].strike == 16800


@pytest.mark.parametrize("changes, reason", [
    ({"signals": {}}, "condition not met"),
    ({"signals": {"vix_rank": 0.5}}, "condition not met"),
    ({"signals": {"vix_rank": 0.9}, "lots": {}}, "lot size unknown"),
    ({"signals": {"vix_rank": 0.9}, "chain": {}}, "no suitable expiry"),
    ({"signals": {"vix_rank": 0.9}, "vix": 90.0}, "no traded strike near the target"),
])
def test_reasons_for_not_trading(changes, reason):
    assert propose(spec(condition=Condition("vix_rank", ">=", 0.7)), state(**changes)) == reason


def test_untraded_protection_means_no_trade():
    s = state()
    del s.chain[(EXPIRY, "PE")][16500.0]
    assert propose(spec(), s) == "protective strike did not trade"


def test_never_enters_on_expiry_day():
    s = state(next_day=EXPIRY)
    assert propose(spec(), s) == "no suitable expiry"


# --- market states and generation ---------------------------------------------------

DAYS = [d.date() for d in pd.bdate_range("2022-01-03", periods=330)]


@pytest.fixture(scope="module")
def big_market(tmp_path_factory):
    from niftydesk.core.store import Store

    folder = tmp_path_factory.mktemp("m")
    with Store(":memory:", folder / "raw") as store:
        create_tables(store)
        sha = store.archive("demo", Fetched("https://x", 200, b"d", datetime.now(IST), None))
        rng, fo, idx, oi = np.random.default_rng(0), [], [], []
        spot = 17000.0
        for day in DAYS:
            spot *= 1 + rng.normal(0, 0.008)
            known = available_at("fo_bhavcopy", day)
            expiry = day + timedelta(days=7 - day.weekday() + 1)
            for e in (expiry, expiry + timedelta(days=7)):
                fo.append(("FUT", e, 0.0, "XX", spot * 1.002, day, known))
                for k in range(int(spot // 50 * 50) - 1000, int(spot) + 1000, 50):
                    for kind in ("CE", "PE"):
                        gap = k - spot if kind == "CE" else spot - k
                        fo.append(("OPT", e, float(k), kind, max(-gap, 0) + 120 * math.exp(-abs(gap) / 300),
                                   day, known))
            idx += [(day, "NIFTY 50", spot), (day, "INDIA VIX", 15 + rng.normal())]
            oi.append((day, "FII", int(rng.integers(40, 60)), 50))
        fo = pd.DataFrame(fo, columns=["kind", "expiry", "strike", "option_type", "close",
                                       "trade_date", "known"])
        append(store, "fo_daily", fo.drop(columns="known").assign(
            contracts=1000, oi_units=1000, oi_change_units=1, lot_size=50), fo["known"], sha)
        idx = pd.DataFrame(idx, columns=["trade_date", "name", "close"]).assign(open=1.0)
        append(store, "index_daily", idx, idx["trade_date"].map(
            lambda d: available_at("index_close", d)), sha)
        oi = pd.DataFrame(oi, columns=["trade_date", "participant", "fut_index_long", "fut_index_short"])
        append(store, "participant_oi", oi, oi["trade_date"].map(
            lambda d: available_at("participant_oi", d)), sha)
        yield store, folder


def morning(day):
    return datetime(day.year, day.month, day.day, 9, 0, tzinfo=IST)


def test_past_decisions_do_not_depend_on_the_future(big_market):
    """What a strategy saw on a past morning equals what the full history says it saw."""
    store, _ = big_market
    everything = {s.day: s for s in market_states(store.as_of(morning(DAYS[-1])))}
    for i in (60, 200, 300):
        then = market_states(store.as_of(morning(DAYS[i])))[-1]
        assert then.day == DAYS[i - 1] and then.next_day is None
        assert dataclasses.replace(everything[then.day], next_day=None) == then
        assert "trend" in then.signals and ("vix_rank" in then.signals) == (i > 252)


def test_a_day_published_after_the_next_open_is_not_used(big_market):
    store, _ = big_market
    late = DAYS[100]
    store.con.execute("BEGIN")
    store.con.execute("UPDATE fo_daily SET available_at = available_at + INTERVAL 5 DAY "
                      "WHERE trade_date = ?", [late])
    days = {s.day for s in market_states(store.as_of(morning(DAYS[-1])))}
    store.con.execute("ROLLBACK")
    assert late not in days and DAYS[99] in days and DAYS[101] in days


def test_screening_holds_one_position_at_a_time(big_market):
    states = market_states(big_market[0].as_of(morning(DAYS[-1])))
    result = screen(spec(min_days=7), states)
    assert 20 <= result["trades"] <= len(DAYS) / 5
    assert result["median_worst"] < 0 < result["median_premium"]


def test_generation_is_repeatable_even_and_recorded(big_market):
    store, folder = big_market
    assert candidates(45, 1) == candidates(45, 1) != candidates(45, 2)
    picks = candidates(45, 1)
    assert len({s.id for _, s in picks}) == 45
    assert {n for n in pd.Series([i.name for i, _ in picks]).value_counts()} == {5}

    rows, _ = generate(store, folder / "evidence", count=9, seed=1)
    generate(store, folder / "evidence", count=9, seed=1)
    assert store.con.execute("SELECT count(*) FROM strategies").fetchone() == (9,)
    assert len(stored(store, usable_only=False)) == 9
    assert len(stored(store)) == sum(not r["problem"] for r in rows)
    events = [e for e, in store.con.execute("SELECT event FROM experiment_events ORDER BY seq").fetchall()]
    assert events == ["STARTED", "FINISHED"] * 2


def test_generation_never_reads_the_holdout(big_market, monkeypatch):
    store, folder = big_market
    seen = []
    from niftydesk.strategy import generate as module

    monkeypatch.setattr(module, "market_states", lambda view: seen.append(view.at) or [])
    generate(store, folder / "evidence", count=1)
    assert seen == [datetime(HOLDOUT_START.year, 1, 1, tzinfo=IST)]


def test_every_template_buys_protection_for_what_it_sells():
    for legs in TEMPLATES.values():
        for kind in ("CE", "PE"):
            assert sum(side for side, k, _ in legs if k == kind) >= 0
