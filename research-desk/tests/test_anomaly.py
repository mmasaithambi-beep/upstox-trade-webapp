"""Component 2. The market below is random numbers, used only to test the arithmetic."""

import json
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from niftydesk.anomaly import detect as det
from niftydesk.anomaly.crypto_context import exchange, update_funding
from niftydesk.anomaly.features import daily_features
from niftydesk.anomaly.study import (
    adjust, event_study, outcomes, passes, run_study, shift_test,
)
from niftydesk.core.clock import HOLDOUT_START, IST, available_at
from niftydesk.core.http import EgressBlocked, Fetched
from niftydesk.data.ingest import append
from niftydesk.data.schema import create_tables

DAYS = [d.date() for d in pd.bdate_range("2022-01-03", periods=90)]


def add_day(store, sha, day, rng):
    spot = 18000 + rng.normal(0, 100)
    base = dict(trade_date=day, strike=0.0, option_type="XX", open=spot, high=spot + 50,
                low=spot - 50, settle=spot, value_inr=1.0, lot_size=50, lot_derived=False)
    rows = [
        base | dict(kind="FUT", expiry=day + timedelta(days=ahead), close=spot * (1 + ahead / 7300),
                    contracts=int(rng.integers(900, 1100)), oi_units=10_000,
                    oi_change_units=int(rng.integers(-500, 500)))
        for ahead in (5, 30, 60)
    ] + [
        base | dict(kind="OPT", expiry=day + timedelta(days=3), strike=18000.0, option_type=side,
                    close=100.0, contracts=int(rng.integers(9000, 11000)),
                    oi_units=int(rng.integers(9000, 11000)), oi_change_units=0)
        for side in ("CE", "PE")
    ]
    append(store, "fo_daily", pd.DataFrame(rows), available_at("fo_bhavcopy", day), sha)
    append(store, "index_daily", pd.DataFrame([
        dict(trade_date=day, name="NIFTY 50", open=spot, high=spot, low=spot, close=spot),
        dict(trade_date=day, name="INDIA VIX", open=15.0, high=15.0, low=15.0,
             close=15 + rng.normal()),
    ]), available_at("index_close", day), sha)
    append(store, "participant_oi", pd.DataFrame([dict(
        trade_date=day, participant="FII", fut_index_long=int(rng.integers(40, 60)),
        fut_index_short=50)]), available_at("participant_oi", day), sha)


@pytest.fixture
def market(store):
    create_tables(store)
    sha = store.archive("demo", Fetched("https://x", 200, b"d", datetime.now(IST), None))
    rng = np.random.default_rng(0)
    for day in DAYS:
        add_day(store, sha, day, rng)
    return store, sha


def morning_after(day):
    return datetime.combine(day + timedelta(days=1), datetime.min.time(), IST) + timedelta(hours=9)


# --- features and scores ----------------------------------------------------

def test_futures_premium_skips_the_contract_about_to_expire(market):
    f = daily_features(market[0].as_of(morning_after(DAYS[-1])))
    premium = f[f.feature == "futures_premium"].value
    assert len(premium) == len(DAYS)
    # 30 days ahead at 1/7300 a day: ln(1 + 30/7300) / 30 x 365 = 4.99%
    assert premium.to_numpy() == pytest.approx(4.9898, abs=1e-3)


def test_no_look_ahead(market):
    """Scores for past days are identical whether or not later days exist."""
    store, _ = market
    cut = DAYS[60]
    then = det.detect(store.as_of(morning_after(cut)))
    now = det.detect(store.as_of(morning_after(DAYS[-1])))
    assert then.trade_date.max().date() == cut and len(then) > 200
    past = now[now.trade_date.dt.date <= cut].reset_index(drop=True)
    pd.testing.assert_frame_equal(then, past)


def test_nothing_about_today_is_known_during_the_session(market):
    day = DAYS[-1]
    during = datetime.combine(day, datetime.min.time(), IST) + timedelta(hours=15)
    assert daily_features(market[0].as_of(during)).trade_date.max().date() == DAYS[-2]


def series(values, **columns):
    days = pd.bdate_range("2022-01-03", periods=len(values))
    known = (days + pd.Timedelta(hours=21)).tz_localize(IST)
    return pd.DataFrame({"trade_date": days, "feature": "vix_change", "value": values,
                         "is_expiry": False, "available_at": known} | columns)


def test_a_spike_is_flagged_and_does_not_hide_the_next_one():
    values = np.tile([-1.0, 0.0, 1.0], 20)
    values[40] = values[50] = 30
    s = det.score_features(series(values))
    assert s[s.flagged].trade_date.tolist() == series(values).trade_date[[40, 50]].tolist()
    assert s[s.flagged].score.tolist() == pytest.approx([30 / 1.4826] * 2)


def test_expiry_days_are_compared_with_expiry_days():
    expiry = np.arange(200) % 5 == 0
    values = np.where(expiry, 10.0, 5.0) + np.tile([-0.1, 0, 0.1, 0], 50)
    g = series(values, is_expiry=expiry, feature="option_volume")
    assert not det.score_features(g).flagged.any()
    assert det.score_features(g.assign(is_expiry=False)).flagged.any()


def test_late_data_delays_every_score_that_used_it():
    g = series(np.tile([-1.0, 0.0, 1.0], 20))
    late = g.available_at[30] + pd.Timedelta(days=6)
    g.loc[30, "available_at"] = late
    s = det.score_features(g).set_index("trade_date")
    assert s.available_at[g.trade_date[30]] == late
    assert s.available_at[g.trade_date[31]] == late
    assert s.available_at[g.trade_date[40]] == g.available_at[40]


# --- the study ---------------------------------------------------------------

def test_shift_test_finds_a_real_effect():
    rng = np.random.default_rng(1)
    flags = rng.random(600) < 0.06
    gap, p = shift_test(flags, rng.normal(size=600) + 2 * flags)
    assert gap == pytest.approx(2, abs=0.6) and p < 0.01


def test_shift_test_is_not_fooled_by_clustered_flags():
    """With no true effect, about 5% of p-values should fall below 0.05, even when both
    flags and outcomes come in clusters (as volatile periods do)."""
    rng = np.random.default_rng(2)
    kernel, hits = np.ones(10), 0
    for _ in range(200):
        flags = np.convolve(rng.normal(size=409), kernel, "valid") > 4.5
        outcome = np.convolve(rng.normal(size=409), kernel, "valid")
        hits += shift_test(flags, outcome)[1] < 0.05
    assert hits <= 20


def test_q_values():
    q = adjust(pd.Series([0.01, 0.04, 0.03, 0.5]))
    assert q.tolist() == pytest.approx([0.04, 0.16 / 3, 0.16 / 3, 0.5])


def index_frame(opens, closes, start="2022-01-03"):
    days = pd.bdate_range(start, periods=len(opens))
    return pd.concat([
        pd.DataFrame({"trade_date": days, "name": "NIFTY 50", "open": opens, "close": closes}),
        pd.DataFrame({"trade_date": days, "name": "INDIA VIX", "open": 1.0, "close": 15.0})])


def test_outcome_is_the_following_session():
    d = outcomes(index_frame([100.0, 200.0, 100.0], [100.0, 202.0, 99.0]))
    assert d.direction.tolist() == pytest.approx([1.0, -1.0])
    assert d["size"].iloc[0] == pytest.approx(1 / (15 / np.sqrt(252)))


def test_scores_published_after_the_next_open_are_not_used():
    n = 100
    scores = det.score_features(series(np.tile([-1.0, 0.0, 1.0, 9.0], 25)))
    after = outcomes(index_frame(np.full(n, 100.0), np.full(n, 101.0)))
    usable = event_study(scores, after).days.iloc[0]
    scores["available_at"] += pd.Timedelta(days=5)
    assert usable > 70 and event_study(scores, after).days.iloc[0] == 0


def test_an_effect_that_exists_only_in_the_crash_does_not_pass():
    rng = np.random.default_rng(4)
    days = pd.bdate_range("2019-06-03", periods=600)
    crash = (days >= "2020-02-15") & (days <= "2020-06-30")
    flags = rng.random(600) < np.where(crash, 0.2, 0.05)
    known = (days + pd.Timedelta(hours=21)).tz_localize(IST)
    scores = pd.DataFrame({"trade_date": days, "feature": "x", "score": np.where(flags, 9.0, 0.0),
                           "available_at": known})

    def result(effect):
        moves = pd.DataFrame({"next_day": days + pd.Timedelta(days=1), "size": rng.random(600),
                              "direction": rng.normal(size=600) + effect * flags}, index=days)
        out = event_study(scores, moves)
        row = out[(out.side == "high") & (out.outcome == "direction")]
        return row["q"].item() <= 0.1, bool(passes(row).item())

    assert result(5.0 * crash) == (True, False)
    assert result(5.0) == (True, True)


def test_study_stops_at_the_holdout_and_is_recorded(market, tmp_path):
    store, sha = market
    add_day(store, sha, HOLDOUT_START + timedelta(days=1), np.random.default_rng(3))
    results, experiment = run_study(store, tmp_path)
    assert results.days.max() < len(DAYS)
    assert (tmp_path / f"{experiment}.csv").exists()
    events = store.con.execute("SELECT event, payload FROM experiment_events ORDER BY seq").fetchall()
    assert [e for e, _ in events] == ["STARTED", "FINISHED"]
    assert json.loads(events[0][1])["params"]["data_before"] == "2025-01-01"


# --- crypto context ----------------------------------------------------------

class FakeBinance:
    def __init__(self, rows, status=200):
        self.rows, self.status, self.urls = rows, status, []

    def get(self, url):
        self.urls.append(url)
        rows, self.rows = self.rows[:1000], self.rows[1000:]
        return Fetched(url, self.status, json.dumps(rows).encode(), datetime.now(IST), None)


def test_funding_history_is_paged_and_dated(store):
    pytest.importorskip("ccxt")
    create_tables(store)
    start = 1_577_836_800_000  # 1 Jan 2020 00:00 UTC
    rows = [{"symbol": "BTCUSDT", "fundingTime": start + i * 28_800_000, "fundingRate": "0.0001"}
            for i in range(1500)]
    http = FakeBinance(rows)
    assert update_funding(store, http) == 1500 and len(http.urls) == 2
    first = store.con.execute("SELECT min(funding_time), min(available_at) FROM crypto_funding").fetchone()
    assert first[1] - first[0] == timedelta(minutes=1)


def test_ccxt_cannot_write_or_reach_an_account():
    pytest.importorskip("ccxt")
    from niftydesk.core.http import ReadOnlyHttp

    client = exchange(ReadOnlyHttp())
    assert not client.apiKey and not client.secret
    with pytest.raises(EgressBlocked):
        client.fetch("https://fapi.binance.com/fapi/v1/order", "POST")
    with pytest.raises(EgressBlocked):
        client.fetch("https://fapi.binance.com/fapi/v2/balance")
    with pytest.raises(ConnectionError, match="451"):
        exchange(FakeBinance([], status=451)).fetch("https://fapi.binance.com/fapi/v1/fundingRate")
