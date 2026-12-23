"""Component 6. Trades and markets are invented; only the judging is under test."""

import copy
import json
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from niftydesk.core.clock import HOLDOUT_START, IST, available_at
from niftydesk.core.experiments import Ledger
from niftydesk.core.http import Fetched
from niftydesk.core.store import Store
from niftydesk.data.ingest import append
from niftydesk.data.schema import create_tables
from niftydesk.validation import judge as module
from niftydesk.validation.audit import Auditor, monthly_points, net_result
from niftydesk.validation.judge import approved, judge, open_holdout
from niftydesk.validation.luck import luck_test

# --- luck -------------------------------------------------------------------------


def test_worthless_strategies_rarely_pass():
    rng = np.random.default_rng(0)
    passes = sum(luck_test(rng.normal(size=(72, 10)), draws=500, seed=i)[1].min() <= 0.05
                 for i in range(200))
    assert passes <= 20  # 5% expected; more than 20 has a chance of about 1 in 1000


def test_a_real_edge_is_found_and_only_that_one():
    x = np.random.default_rng(1).normal(size=(72, 10))
    x[:, 4] += 0.8
    _, p = luck_test(x, draws=2000)
    assert p[4] <= 0.01 and np.delete(p, 4).min() > 0.05


def test_more_attempts_make_the_same_result_less_convincing():
    x = np.random.default_rng(2).normal(size=(72, 60))
    x[:, 0] += 0.3
    assert luck_test(x[:, :1])[1][0] < luck_test(x[:, :10])[1][0] < luck_test(x)[1][0]


def test_lopsided_results_do_not_fool_it():
    """Many small wins and an occasional big loss, worth nothing on average."""
    rng = np.random.default_rng(3)
    passes = 0
    for i in range(100):
        x = np.where(rng.random((72, 33)) < 0.1, -2.7, 0.3) + rng.normal(0, 0.1, (72, 33))
        passes += luck_test(x, draws=500, seed=i)[1].min() <= 0.05
    assert passes <= 12  # 5 expected


def test_no_trades_is_never_evidence():
    _, p = luck_test(np.zeros((72, 2)), draws=500)
    assert (p == 1).all()


# --- a small market with weekly put spreads that always win -----------------------------

ALL_DAYS = [d.date() for d in pd.bdate_range("2019-01-01", "2026-06-30")]
WEEKS = [d for d in ALL_DAYS if d.weekday() == 0][::4]  # decide on every fourth Monday


def trade(monday, edge=30.0):
    """Decide Monday, enter Tuesday at 100 and 60, leave Wednesday `edge` points better."""
    legs = [[-1, "PE", 17000.0, 100.0, 100.0 - edge], [1, "PE", 16900.0, 60.0, 60.0]]
    t = {"decided": str(monday), "entered": str(monday + timedelta(1)),
         "exited": str(monday + timedelta(2)), "why": "time",
         "expiry": str(monday + timedelta(3)), "quantity": 50, "legs": legs,
         "risk": (100 - (99.0 - 60.6)) * 50}
    return {**t, "net": net_result(t, None)}


@pytest.fixture
def world(tmp_path):
    """(store, add) where add(id, trades) records a finished backtest."""
    with Store(":memory:", tmp_path / "raw") as store:
        create_tables(store)
        sha = store.archive("demo", Fetched("https://x", 200, b"d", datetime.now(IST), None))
        rng, fo = np.random.default_rng(0), []
        world_trades = {}
        for monday in WEEKS:
            t = trade(monday, 10 + rng.normal(0, 8))
            world_trades[monday] = t
            for day, i in ((monday, 3), (monday + timedelta(1), 3), (monday + timedelta(2), 4)):
                fo += [(day, monday + timedelta(3), leg[2], leg[1], leg[i]) for leg in t["legs"]]
        fo = pd.DataFrame(fo, columns=["trade_date", "expiry", "strike", "option_type", "close"])
        append(store, "fo_daily", fo.assign(kind="OPT", contracts=1000, lot_size=50, settle=0.0),
               fo["trade_date"].map(lambda d: available_at("fo_bhavcopy", d)), sha)
        idx = pd.DataFrame({"trade_date": ALL_DAYS, "name": "NIFTY 50", "close": 17000.0})
        append(store, "index_daily", idx, idx["trade_date"].map(
            lambda d: available_at("index_close", d)), sha)

        def add(strategy, trades, finish=True):
            with Ledger(store).run("backtest", "demo", {"strategy_id": strategy}, [sha]) as run:
                if finish:
                    path = tmp_path / f"{run.id}.json"
                    path.write_text(json.dumps(trades))
                    run.finish({}, path)
        store.demo = world_trades
        yield store, add


def early(store):
    return [t for d, t in store.demo.items() if d < date(2024, 12, 20)]


def late(store):
    return [t for d, t in store.demo.items() if d >= HOLDOUT_START]


def test_a_genuine_edge_passes_both_stages_once(world, tmp_path):
    store, add = world
    add("good", early(store))
    verdict, = judge(store, tmp_path)
    assert verdict["reasons"] == [] and verdict["problems"] == []
    assert approved(store) == []  # one stage is not enough
    seen = []
    result = open_holdout(store, "good", lambda: seen.append(1) or late(store), tmp_path)
    assert result["reasons"] == [] and approved(store) == ["good"] and result["max_luck"] == 0.05
    with pytest.raises(PermissionError, match="one attempt"):
        open_holdout(store, "good", lambda: seen.append(1), tmp_path)
    assert seen == [1] and Ledger(store).verify() == []


def test_the_holdout_stays_shut_without_a_pass(world, tmp_path):
    store, add = world
    add("bad", [trade(d, -5.0) for d in WEEKS[:3]])
    with pytest.raises(PermissionError):
        open_holdout(store, "bad", lambda: pytest.fail("opened"), tmp_path)
    judge(store, tmp_path)
    with pytest.raises(PermissionError):
        open_holdout(store, "bad", lambda: pytest.fail("opened"), tmp_path)


def test_a_crash_still_uses_up_the_attempt(world, tmp_path):
    store, add = world
    add("good", early(store))
    judge(store, tmp_path)
    with pytest.raises(ZeroDivisionError):
        open_holdout(store, "good", lambda: 1 / 0, tmp_path)
    with pytest.raises(PermissionError, match="one attempt"):
        open_holdout(store, "good", lambda: late(store), tmp_path)


def test_each_further_attempt_faces_a_stricter_limit(world, tmp_path):
    store, add = world
    add("a", early(store))
    add("b", early(store))
    judge(store, tmp_path)
    limits = [open_holdout(store, s, lambda: late(store), tmp_path)["max_luck"] for s in "ab"]
    assert limits == [0.05, 0.025]


def test_early_trades_cannot_pose_as_holdout_results(world, tmp_path):
    store, add = world
    add("good", early(store))
    judge(store, tmp_path)
    r = open_holdout(store, "good", lambda: early(store), tmp_path)
    assert any("trade log" in x for x in r["reasons"]) and approved(store) == []


def test_unfinished_attempts_are_not_forgotten(world, tmp_path):
    store, add = world
    add("good", early(store))
    add("lost", [], finish=False)
    with pytest.raises(ValueError, match="lost"):
        judge(store, tmp_path)


def test_changed_evidence_is_refused(world, tmp_path):
    store, add = world
    add("good", early(store))
    path = next(p for p in tmp_path.glob("*.json"))
    path.write_text(path.read_text() + " ")
    with pytest.raises(ValueError, match="not intact"):
        judge(store, tmp_path)


def test_plain_reasons_for_refusal(world, tmp_path):
    store, add = world
    add("few", early(store)[:5])
    reasons = judge(store, tmp_path)[0]["reasons"]
    assert "only 5 trades" in reasons


# --- audit ------------------------------------------------------------------------------

def change(path, value):
    def apply(t):
        target = t
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value(target[path[-1]])
    return apply


@pytest.mark.parametrize("tamper", [
    change(["net"], lambda v: v + 1), change(["risk"], lambda v: v - 10),
    change(["quantity"], lambda v: 100), change(["legs", 0, 3], lambda v: v + 0.05),
    change(["legs", 1, 4], lambda v: v + 0.05), change(["legs", 0, 2], lambda v: v + 50),
    change(["exited"], lambda v: "2025-01-02"), change(["entered"], lambda v: "2019-01-07"),
    change(["legs", 1, 0], lambda v: -1), change(["why"], lambda v: "expiry"),
])
def test_tampering_is_caught(world, tamper):
    store, _ = world
    good = early(store)[0]
    bad = copy.deepcopy(good)
    tamper(bad)
    auditor = Auditor(store.as_of(datetime(2025, 1, 1, tzinfo=IST)), [good, bad])
    assert auditor.problems([good], date(2019, 1, 1), HOLDOUT_START) == []
    assert auditor.problems([bad], date(2019, 1, 1), HOLDOUT_START)


def test_overlapping_trades_are_caught(world):
    store, _ = world
    t = early(store)[0]
    auditor = Auditor(store.as_of(datetime(2025, 1, 1, tzinfo=IST)), [t])
    assert "overlaps" in auditor.problems([t, t], date(2019, 1, 1), HOLDOUT_START)[0]


def test_months_without_trades_count_as_zero():
    t = {"exited": "2019-03-05", "quantity": 50}
    assert monthly_points([t], [100.0], date(2019, 1, 1), date(2019, 4, 30)) == [0, 0, 2, 0]


def test_only_the_command_line_connects_the_judge_to_holdout_trades():
    """The judge may not run strategies itself, and nothing else may open the holdout."""
    from pathlib import Path

    root = Path(module.__file__).parents[1]
    users = {p.relative_to(root).as_posix() for p in root.rglob("*.py")
             if "replay_holdout" in p.read_text(encoding="utf-8")}
    assert users == {"backtest/run.py", "cli.py"}
