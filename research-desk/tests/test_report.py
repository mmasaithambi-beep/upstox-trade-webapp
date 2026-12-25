"""Component 10: the report, and the morning run that feeds paper trading."""

import json
import re
from datetime import date, datetime, timedelta

import pytest

from niftydesk import cli
from niftydesk.core.clock import IST, available_at
from niftydesk.core.config import Settings
from niftydesk.core.experiments import Ledger
from niftydesk.core.http import Fetched
from niftydesk.core.store import Store
from niftydesk.data import ingest as ing
from niftydesk.data.schema import create_tables
from niftydesk.report.facts import change, gather, newest_day, short_text
from niftydesk.report.page import _step, render, rupees
from niftydesk.risk.desk import RiskDesk

DAY, BEFORE = date(2026, 12, 22), date(2026, 12, 21)
NOW = datetime(2026, 12, 23, 9, 10, tzinfo=IST)
NEWS = {"headlines": 9, "driver_count": 6, "driver_tone": -0.25}


def add_row(store, table, **values):
    names = ", ".join(values)
    store.con.execute(f"INSERT INTO {table} ({names}) VALUES ({', '.join('?' * len(values))})",
                      list(values.values()))


@pytest.fixture
def store(tmp_path):
    with Store(":memory:", tmp_path) as s:
        create_tables(s)
        for day, close in ((BEFORE, 25000.0), (DAY, 25250.0)):
            for name, value in (("NIFTY 50", close), ("INDIA VIX", 14.0)):
                add_row(s, "index_daily", trade_date=day, name=name, close=value,
                        available_at=available_at("index_close", day), source_sha256="i")
            add_row(s, "fo_daily", trade_date=day, kind="FUT", expiry=date(2026, 12, 29), close=close,
                    available_at=available_at("fo_bhavcopy", day), source_sha256="f")
        yield s


def facts(store, expected=DAY, headlines=()):
    return gather(store, DAY, NOW, expected, NEWS, list(headlines), {}, (0.5, 0.01))


def quote(store, bid, ask, strike=25250.0, at=datetime(2026, 12, 22, 12, 0, tzinfo=IST), is_open=True):
    add_row(store, "option_chain", snapshot_at=at, market_open=is_open, expiry=date(2026, 12, 29),
            strike=strike, option_type="CE", spot=25250.0, bid=bid, ask=ask, volume_units=100,
            available_at=at, source_sha256="q")


def test_the_figures_are_the_stored_ones(store):
    f = facts(store)
    assert newest_day(store) == DAY
    assert f["nifty"][-1]["close"] == 25250 and change(f["nifty"]) == pytest.approx(1.0)
    page = render(f, 3.5)
    assert "25,250.00" in page and "+1.00% on the session before" in page
    assert "NIFTY 25,250.00 (+1.0%), VIX 14.00 (+0.0%)" in short_text(f)


def test_a_session_needs_both_files(store):
    late = DAY + timedelta(days=1)
    add_row(store, "fo_daily", trade_date=late, kind="FUT", expiry=date(2026, 12, 29),
            available_at=NOW, source_sha256="f")
    assert newest_day(store) == DAY


def test_a_correction_replaces_the_first_figure(store):
    add_row(store, "index_daily", trade_date=DAY, name="NIFTY 50", close=25300.0,
            available_at=NOW, source_sha256="fix")
    f = facts(store)
    assert [p["close"] for p in f["nifty"]] == [25000, 25300]


def test_bid_ask_gaps_by_hand(store):
    for n, (bid, ask) in enumerate(((99, 101), (98, 102), (97, 103))):  # halves 1, 2, 3 around 100
        quote(store, bid, ask, strike=25250.0 + 50 * n)
    quote(store, 90, 110, strike=27000.0)      # too far from NIFTY
    quote(store, 90, 110, strike=25000.0, is_open=False)       # market closed
    quote(store, 0, 110, strike=25050.0)                       # nobody bidding
    (g,) = facts(store)["gaps"]
    assert (g["premium"], g["quotes"], g["real"], g["assumed"]) == ("50 to 200", 3, 2, 1)


def test_paper_trades_and_decisions(store):
    ledger = Ledger(store)
    trade = {"id": "a-1", "label": "UNPROVEN", "opened": "2026-12-21T15:12:00+05:30",
             "expiry": "2026-12-29", "quantity": 65, "legs": [[-1, "CE", 25500.0, 40.0]]}
    ledger.note("p", "PAPER_OPEN", {"strategy_id": "a", "trade": trade})
    ledger.note("p", "PAPER_CLOSE", {"strategy_id": "a", "id": "a-1", "day": "2026-12-22",
                                     "why": "stop", "net": -1234.0})
    ledger.note("p", "PAPER_SKIP", {"strategy_id": "b", "day": "2026-12-22", "reason": "too risky"})
    ledger.note("p", "PAPER_SKIP", {"strategy_id": "b", "day": "2026-12-21", "reason": "old"})
    paper = facts(store)["paper"]
    assert paper["decisions"] == [("a", "closed a trade (stop)"), ("b", "too risky")]
    assert paper["net"] == -1234 and not paper["open"] and len(paper["closed"]) == 1
    assert "-Rs 1,234" in render(facts(store), 3.5)


def test_problems_come_first(store):
    text = " ".join(facts(store, expected=date(2026, 12, 23))["attention"])
    assert "files for 23 Dec are missing" in text and "No live quotes" in text
    assert "calendar could not be read" in " ".join(facts(store, expected=None)["attention"])
    RiskDesk(store).halt(NOW, "drawdown")
    f = facts(store)
    assert "New paper trades are stopped: drawdown" in f["attention"]
    assert "STOPPED" in render(f, 3.5)


def test_a_damaged_record_is_reported(store):
    Ledger(store).note("p", "PAPER_SKIP", {"strategy_id": "b", "day": "2026-12-22", "reason": "x"})
    assert not any("record has" in a for a in facts(store)["attention"])
    store.con.execute("UPDATE experiment_events SET payload = replace(payload, 'x', 'y')")
    assert any("record has" in a for a in facts(store)["attention"])


def test_headlines_cannot_put_code_in_the_page(store):
    page = render(facts(store, headlines=[{"title": "<script>alert(1)</script>", "tone": 1.0}]), 3.5)
    assert "<script>alert" not in page and "&lt;script&gt;alert(1)" in page


def test_the_page_loads_nothing(store):
    page = render(facts(store), 3.5)
    assert "default-src 'none'" in page and not re.search(r"(src|href)\s*=", page)


def test_an_empty_database_still_gives_a_page(tmp_path):
    with Store(":memory:", tmp_path) as s:
        create_tables(s)
        assert newest_day(s) is None
        f = gather(s, DAY, NOW, DAY, {}, [], {}, (0.5, 0.01))
        assert "NIFTY unknown" in short_text(f) and "Not scored" in render(f, 3.5)


@pytest.mark.parametrize("amount,text", [(500000, "Rs 5,00,000"), (12345678, "Rs 1,23,45,678"),
                                         (-2345.6, "-Rs 2,346"), (999, "Rs 999"), (-0.2, "Rs 0")])
def test_rupees(amount, text):
    assert rupees(amount) == text


def test_axis_steps_are_round():
    assert [_step(x) for x in (4000, 850, 90, 0)] == [1000, 500, 50, 1]


# ---- the days to download, and the morning run


class Calendar:
    """Upstox: candles for `candles`, and sessions on weekdays except `closed`."""

    def __init__(self, candles, closed=()):
        self.candles, self.closed = candles, closed

    def get(self, url):
        if "timings" in url:
            day = date.fromisoformat(url[-10:])
            start = datetime(day.year, day.month, day.day, 9, 15, tzinfo=IST).timestamp() * 1000
            is_open = day.weekday() < 5 and day not in self.closed
            data = [{"exchange": "NFO", "start_time": start, "end_time": start + 23_000_000}] * is_open
        else:
            data = {"candles": [[f"{d}T00:00:00+05:30", 1, 1, 1, 25000.0] for d in self.candles]}
        return Fetched(url, 200, json.dumps({"data": data}).encode(), datetime.now(IST), None)


def clock(monkeypatch, module, now):
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(module, "datetime", Fixed)


def test_todays_files_are_wanted_before_the_candle_exists(store, monkeypatch):
    today = date(2026, 12, 23)
    clock(monkeypatch, ing, datetime(2026, 12, 23, 21, 15, tzinfo=IST))
    days = ing.update_calendar(store, Calendar([BEFORE, DAY]), BEFORE, today)
    assert days == [BEFORE, DAY, today]
    clock(monkeypatch, ing, datetime(2026, 12, 24, 9, 10, tzinfo=IST))  # before that day's files
    assert ing.update_calendar(store, Calendar([BEFORE, DAY]), BEFORE, date(2026, 12, 24))[-1] == today


def test_a_holiday_is_not_wanted_and_a_false_day_is_dropped(store, monkeypatch):
    friday = date(2026, 12, 25)
    clock(monkeypatch, ing, datetime(2026, 12, 25, 21, 15, tzinfo=IST))
    assert friday not in ing.update_calendar(store, Calendar([DAY], [friday]), DAY, friday)
    later = date(2027, 1, 4)
    store.con.execute("INSERT OR REPLACE INTO trading_days VALUES (?, NULL)", [friday])
    clock(monkeypatch, ing, datetime(2027, 1, 4, 21, 15, tzinfo=IST))
    assert friday not in ing.update_calendar(store, Calendar([DAY]), DAY, later)


@pytest.fixture
def desk(tmp_path, monkeypatch):
    settings = Settings(tmp_path, telegram_bot_token="t", telegram_chat_id="1")
    sent = []
    monkeypatch.setattr(cli, "notify", lambda store, s: [])
    monkeypatch.setattr(cli, "add", lambda store, now, key, text: sent.append((key, text)))
    return settings, sent


def test_the_morning_downloads_before_it_reports(desk, monkeypatch):
    settings, sent = desk
    order = []
    monkeypatch.setattr(cli, "ingest", lambda *a: order.append("download") or {})
    monkeypatch.setattr(cli, "write_report", lambda *a: order.append("report"))
    cli.morning(settings, None)
    assert order == ["download", "report"] and not sent


def test_the_collector_starts_with_the_morning_run(monkeypatch):
    order = []
    monkeypatch.setattr(cli, "morning", lambda *a: order.append("morning"))
    monkeypatch.setattr(cli, "collect", lambda *a, **k: order.append("collect"))
    cli.run_collect(type("Args", (), {"every": 180}))
    assert order == ["morning", "collect"]


def test_a_failed_morning_does_not_stop_the_collector(desk, monkeypatch, capsys):
    def fail(*a):
        raise ConnectionError("offline")

    monkeypatch.setattr(cli, "ingest", fail)
    monkeypatch.setattr(cli, "write_report", fail)
    cli.morning(desk[0], None)
    out = capsys.readouterr().out
    assert "Morning download failed" in out and "Report failed" in out


def test_the_morning_waits_for_other_tasks(desk, monkeypatch):
    waits = []

    class Watched(Store):
        def __init__(self, *args):
            waits.append(args[2])
            super().__init__(*args)

    monkeypatch.setattr(cli, "Store", Watched)
    monkeypatch.setattr(cli, "ingest", lambda *a: {})
    monkeypatch.setattr(cli, "write_report", lambda *a: None)
    cli.morning(desk[0], None)
    assert waits == [cli.MORNING_WAIT] * 2 and cli.MORNING_WAIT >= 300
