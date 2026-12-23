from datetime import date, datetime, timedelta, timezone

import pytest

from niftydesk.core.clock import IST, available_at, derivatives_session
from niftydesk.core.http import Fetched

DAY = date(2026, 12, 22)


def ist(*args):
    return datetime(*args, tzinfo=IST)


@pytest.fixture
def prices(store):
    store.con.execute("CREATE TABLE px (d DATE, close DOUBLE, available_at TIMESTAMPTZ)")
    store.con.execute("INSERT INTO px VALUES (?, 100, ?), (?, 101, ?), (?, 102, ?)", [
        DAY, ist(2026, 12, 22, 21),
        DAY, ist(2026, 12, 24, 10),  # a later correction of the same day
        date(2026, 12, 23), ist(2026, 12, 23, 21),
    ])
    store.register_pit_table("px", ["d"])
    return store


def closes(store, *at):
    return store.as_of(ist(*at)).read("px")["close"].tolist()


def test_todays_file_is_invisible_during_todays_session(prices):
    assert closes(prices, 2026, 12, 22, 15, 40) == []
    assert closes(prices, 2026, 12, 22, 21) == [100]


def test_corrections_appear_only_once_published(prices):
    assert closes(prices, 2026, 12, 23, 22) == [100, 102]
    assert closes(prices, 2026, 12, 24, 10) == [101, 102]


def test_unsafe_reads_are_refused(prices):
    with pytest.raises(ValueError, match="timezone"):
        prices.as_of(datetime(2026, 12, 23))
    with pytest.raises(KeyError):
        prices.as_of(ist(2026, 12, 23)).read("source_files")
    prices.con.execute("CREATE TABLE undated (d DATE)")
    with pytest.raises(ValueError, match="available_at"):
        prices.register_pit_table("undated", ["d"])


def test_publication_rule():
    rule = ist(2026, 12, 22, 21)
    early = datetime(2026, 12, 22, 13, 35, tzinfo=timezone.utc)  # 19:05 IST
    late = rule + timedelta(hours=12)
    reupload = rule + timedelta(days=900)
    assert available_at("fo_bhavcopy", DAY) == rule
    assert available_at("fo_bhavcopy", DAY, early) == rule
    assert available_at("fo_bhavcopy", DAY, late) == late
    assert available_at("fo_bhavcopy", DAY, reupload) == rule
    assert available_at("index_close", DAY) == ist(2026, 12, 23)


def test_derivatives_close_changed_in_august_2026():
    assert derivatives_session(date(2026, 7, 31))[1] == ist(2026, 7, 31, 15, 30)
    assert derivatives_session(date(2026, 8, 3))[1] == ist(2026, 8, 3, 15, 40)


def test_archive_keeps_exact_bytes_and_rejects_errors(store):
    f = Fetched("https://x/y", 200, b"real bytes", ist(2026, 12, 22, 22), None)
    store.archive("demo", f)
    store.archive("demo", f)
    rows = store.con.execute("SELECT sha256, path FROM source_files").fetchall()
    assert len(rows) == 1 and open(rows[0][1], "rb").read() == b"real bytes"
    with pytest.raises(ValueError, match="404"):
        store.archive("demo", Fetched("https://x/y", 404, b"nope", f.fetched_at, None))
