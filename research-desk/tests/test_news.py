"""Component 3. Headlines here are invented."""

from datetime import datetime, timedelta

import duckdb
import pytest

from niftydesk import cli
from niftydesk.core.clock import IST
from niftydesk.core.config import Settings
from niftydesk.core.http import Fetched, check_url
from niftydesk.core.store import Store
from niftydesk.data.schema import create_tables
from niftydesk.news.collect import QUERIES, fetch_news, parse_feed, update_news
from niftydesk.news.summary import news_tone, scored_headlines
from niftydesk.news.tone import explain

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=IST)


@pytest.mark.parametrize("title, kind, tone", [
    # The same word means opposite things for different subjects.
    ("Crude oil falls 3% on supply hopes", "driver", 1),
    ("Rupee falls to new low against dollar", "driver", -1),
    ("Easing crude helps importers", "driver", 1),
    ("India inflation may not cool before June", "driver", -1),
    # Policy, flows, and phrases that contain misleading words.
    ("RBI repo rate increased to 6%", "driver", -1),
    ("RBI cuts repo rate by 25 basis points", "driver", 1),
    ("FIIs sold shares worth Rs 4,000 crore", "driver", -1),
    ("Foreign investors return as net buyers", "driver", 1),
    ("Fed turns less hawkish", "driver", 1),
    ("Sensex erases losses in final hour", "recap", 1),
    ("Nifty snaps five-day rally", "recap", -1),
    # What the market did is a recap even when a driver is named.
    ("Sensex falls 400 points as crude oil climbs", "recap", -1),
    ("Stock markets decline on foreign fund outflows", "recap", -1),
    # A tacked-on question does not hide the statement before it.
    ("Sensex sheds 446 points; check details?", "recap", -1),
    ("Why did the Nifty crash today?", "recap", 0),
    # Not about NIFTY.
    ("Acme Industries Share Price", "other", 0),
    ("Acme shares surge 12% on stock split", "other", 0),
    ("Gold drops as Fed rate hike looms", "other", 0),
    ("Nifty prediction for tomorrow: key levels", "other", 0),
    ("आज बाजार में तेजी संभव", "other", 0),
])
def test_tone(title, kind, tone):
    t = explain(title)
    assert (t.kind, t.tone) == (kind, tone), t.why


def feed(*items, at=NOW, status=200):
    body = "".join(
        f"<item><title>{title} - {source}</title><guid>{guid}</guid>"
        f"<pubDate>{stated:%a, %d %b %Y %H:%M:%S} +0530</pubDate><source>{source}</source></item>"
        for guid, title, source, stated in items)
    xml = f"<rss><channel>{body}</channel></rss>".encode()
    return Fetched("https://news.google.com/rss/search", status, xml, at, None)


class Feeds:
    def __init__(self, f):
        self.f = f

    def get(self, url, params):
        check_url(url)
        return self.f


@pytest.fixture
def db(store):
    create_tables(store)
    return store


def headlines(f):
    return fetch_news(Feeds(f))


def test_feed_titles_lose_the_publisher_suffix():
    df = parse_feed(feed(("a", "Crude falls", "Daily News", NOW)))
    assert df.title.tolist() == ["Crude falls"] and df.source.tolist() == ["Daily News"]


def test_a_headline_counts_only_from_when_we_saw_it(db):
    claimed = NOW - timedelta(hours=5)
    lines = update_news(db, headlines(feed(("a", "Crude falls", "X", claimed))))
    assert len(lines) == len(QUERIES) and lines[0].endswith("1 new") and lines[1].endswith("0 new")
    assert db.as_of(NOW - timedelta(minutes=1)).read("news_items").empty
    update_news(db, headlines(feed(("a", "Crude falls", "X", claimed), at=NOW + timedelta(hours=1))))
    seen = db.as_of(NOW + timedelta(hours=2)).read("news_items")
    assert len(seen) == 1 and seen.available_at[0] == NOW


def test_an_unavailable_feed_is_reported(db):
    assert "HTTP 503" in update_news(db, headlines(feed(status=503)))[0]


def test_copies_and_old_stories_are_counted_once_or_not_at_all(db):
    update_news(db, headlines(feed(
        ("a", "Crude oil falls 3%", "X", NOW), ("b", "Crude Oil Falls 3%!", "Y", NOW),
        ("c", "Rupee falls again", "X", NOW - timedelta(days=9)))))
    d = scored_headlines(db.as_of(NOW), NOW - timedelta(hours=24))
    assert len(d) == 1 and d.title[0].lower().startswith("crude oil falls 3%")


def test_summary_keeps_price_recaps_apart_and_needs_enough_headlines(db):
    rows = [(f"d{i}", f"Crude oil falls {i}%", "X", NOW) for i in range(5)]
    rows += [(f"r{i}", f"Sensex falls {i}00 points", "X", NOW) for i in range(4)]
    update_news(db, headlines(feed(*rows)))
    t = news_tone(db.as_of(NOW), NOW - timedelta(hours=24))
    assert (t["driver_tone"], t["driver_count"]) == (1, 5)
    assert (t["recap_tone"], t["recap_count"]) == (None, 4)


def test_a_busy_database_is_waited_for(tmp_path, monkeypatch):
    real, attempts = duckdb.connect, []

    def busy(path):
        attempts.append(path)
        if len(attempts) < 3:
            raise duckdb.IOException("in use")
        return real(":memory:")

    monkeypatch.setattr("niftydesk.core.store.duckdb.connect", busy)
    monkeypatch.setattr("niftydesk.core.store.time.sleep", lambda s: None)
    Store(tmp_path / "x.duckdb", tmp_path)
    assert len(attempts) == 3
    attempts.clear()
    with pytest.raises(duckdb.IOException):
        Store(tmp_path / "x.duckdb", tmp_path, wait_seconds=0)


def test_the_database_stays_free_while_news_downloads(tmp_path, monkeypatch):
    """Another program must be able to open it, however slow the connection is."""
    def download(http):
        Store(tmp_path / "desk.duckdb", tmp_path, wait_seconds=0).con.close()
        opened_early.append(bool(stores))
        return []

    class Watched(Store):
        def __init__(self, *args):
            stores.append(args)
            super().__init__(*args)

    stores, opened_early = [], []
    monkeypatch.setattr(cli, "load_settings", lambda: Settings(tmp_path))
    monkeypatch.setattr(cli, "fetch_news", download)
    monkeypatch.setattr(cli, "Store", Watched)
    cli.run_news(type("Args", (), {"no_update": False, "hours": 24, "rows": 5}))
    assert opened_early == [False] and stores
