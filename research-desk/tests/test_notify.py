"""Component 9. Telegram itself is replaced by a stand-in; nothing is sent."""

import json
import traceback
from datetime import date, datetime, timedelta

import pytest
import requests

from niftydesk import cli
from niftydesk.core.clock import IST
from niftydesk.core.config import Settings, load_settings, save_to_env_file
from niftydesk.core.experiments import Ledger
from niftydesk.core.http import TelegramSender
from niftydesk.core.store import Store
from niftydesk.data.schema import create_tables
from niftydesk.notify.messages import daily_message
from niftydesk.notify.outbox import add, collect_events, deliver
from niftydesk.risk.desk import RiskDesk

KEY = "123456:" + "A" * 35
NOW = datetime(2026, 12, 24, 21, 20, tzinfo=IST)


class Reply:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return json.loads(self.body) if isinstance(self.body, str) else self.body


class Session:
    def __init__(self, reply=None):
        self.reply, self.calls = reply or Reply({"ok": True, "result": {}}), []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
def store(tmp_path):
    with Store(":memory:", tmp_path) as s:
        create_tables(s)
        yield s


OPEN = {"strategy_id": "abc", "trade": {
    "id": "abc-1", "label": "unproven", "expiry": "2026-12-29", "quantity": 65, "risk": 6180.0,
    "legs": [[-1, "PE", 25000.0, 30.5], [1, "PE", 24900.0, 10.0]]}}
CLOSE = {"strategy_id": "abc", "id": "abc-1", "why": "expiry", "net": -1234.5, "day": "2026-12-24"}


# --- sending --------------------------------------------------------------------------

def test_sends_only_to_telegram_and_only_text():
    session = Session()
    TelegramSender(KEY, session).send("42", "hello")
    (url, kw), = session.calls
    assert url == f"https://api.telegram.org/bot{KEY}/sendMessage"
    assert kw["json"]["chat_id"] == "42" and kw["json"]["text"] == "hello"
    assert kw["allow_redirects"] is False


@pytest.mark.parametrize("reply", [
    requests.ConnectionError(f"failed: https://api.telegram.org/bot{KEY}/sendMessage"),
    Reply({"ok": False, "description": "Unauthorized"}, 401), Reply("not json"), Reply({}), Reply("[]"),
])
def test_the_key_never_appears_in_errors(reply):
    with pytest.raises(ConnectionError) as caught:
        TelegramSender(KEY, Session(reply)).send("42", "hello")
    assert KEY not in "".join(traceback.format_exception(caught.value))
    assert caught.value.__context__ is None


@pytest.mark.parametrize("key", ["", "hello", "123:short", KEY + "/../x", KEY + "\n"])
def test_malformed_keys_are_refused_without_repeating_them(key):
    with pytest.raises(ValueError) as e:
        TelegramSender(key, Session())
    assert not key or key not in str(e.value)


def test_setup_accepts_only_the_code_in_a_private_chat():
    def update(text, chat, kind="private"):
        return {"message": {"text": text, "chat": {"id": chat, "type": kind}}}

    updates = [update("hi", 1), update("123456", 2, "group"), {"edited_message": {}}, update("123456", 3)]
    s = TelegramSender(KEY, Session(Reply({"ok": True, "result": updates})))
    assert s.find_chat("123456") == "3" and s.find_chat("654321") is None


def test_settings_hide_the_key(tmp_path):
    (tmp_path / ".env").write_text(f"UPSTOX_ANALYTICS_TOKEN=u\nTELEGRAM_BOT_TOKEN={KEY}\nTELEGRAM_CHAT_ID=\n")
    save_to_env_file("TELEGRAM_CHAT_ID", "42", tmp_path)
    s = load_settings(tmp_path)
    assert (s.upstox_analytics_token, s.telegram_bot_token, s.telegram_chat_id) == ("u", KEY, "42")
    assert KEY not in repr(s)


# --- what is sent, and when --------------------------------------------------------------

def sent(store, send=None):
    texts = []
    lines = deliver(store, lambda: NOW, send or texts.append)
    return texts, lines


def test_new_events_are_sent_once_and_old_ones_never(store):
    ledger = Ledger(store)
    ledger.note("paper:abc", "PAPER_OPEN", OPEN)
    collect_events(store, NOW)  # switched on now: history is not sent
    assert sent(store) == ([], [])
    ledger.note("paper:abc", "PAPER_OPEN", OPEN)
    ledger.note("paper:abc", "PAPER_SKIP", {"strategy_id": "abc", "day": "2026-12-24", "reason": "x"})
    ledger.note("paper:abc", "PAPER_CLOSE", CLOSE)
    RiskDesk(store).halt(NOW, "equity fell")
    collect_events(store, NOW)
    collect_events(store, NOW)
    texts, _ = sent(store)
    assert len(texts) == 3
    assert "SELL 65 x 25000 PE @ 30.5" in texts[0] and "UNPROVEN" in texts[0]
    assert "No order was sent" in texts[0]
    assert "Rs -1,234" in texts[1] and "STOPPED\nequity fell" in texts[2]
    assert sent(store) == ([], [])


def test_failures_are_retried_in_order(store):
    for i in range(3):
        add(store, NOW + timedelta(seconds=i), f"k{i}", f"m{i}")
    got = []

    def flaky(text):
        if text == "m1" and len(got) == 1:
            got.append("failed")
            raise ConnectionError("Telegram: Timeout")
        got.append(text)

    _, lines = sent(store, flaky)
    assert "2 waiting" in lines[0]
    sent(store, flaky)
    assert got == ["m0", "failed", "m1", "m2"]


def test_a_day_is_reported_once(store):
    add(store, NOW, "daily:2026-12-24", "first")
    add(store, NOW, "daily:2026-12-24", "second")
    assert sent(store)[0] == ["first"]


def test_daily_check_reports_trouble(store):
    text = daily_message(store, NOW, True)
    assert "NEEDS ATTENTION" in text and "No live quotes" in text and "NSE's files" in text
    assert "all well" in daily_message(store, NOW, False)
    assert "could not be read" in daily_message(store, NOW, None)
    assert "! it broke" in daily_message(store, NOW, False, "it broke")


def test_daily_check_when_all_is_well(store):
    for table, columns in (
        ("option_chain", f"TIMESTAMPTZ '{NOW - timedelta(hours=8)}' snapshot_at, true market_open"),
        ("fo_daily", "DATE '2026-12-24' trade_date"),
    ):
        store.con.execute(f"INSERT INTO {table} BY NAME SELECT {columns}, "
                          f"TIMESTAMPTZ '{NOW}' available_at, 'x' source_sha256")
    ledger = Ledger(store)
    ledger.note("p", "PAPER_OPEN", OPEN)
    ledger.note("p", "PAPER_OPEN", OPEN)
    ledger.note("p", "PAPER_CLOSE", CLOSE)
    ledger.note("p", "PAPER_SKIP", {"strategy_id": "abc", "day": "2026-12-24", "reason": "condition not met"})
    text = daily_message(store, NOW, True)
    assert "all well" in text and "Live quote sets saved: 1" in text
    assert "1 open, 1 closed, net Rs -1,234" in text and "abc: condition not met" in text
    fingerprint = text.rsplit(" ", 1)[1]
    assert ledger.contains(fingerprint) and not ledger.contains("0" * 16)
    store.con.execute("DELETE FROM experiment_events WHERE seq = 4")
    assert ledger.verify() == [] and not ledger.contains(fingerprint)  # only the phone's copy shows it


def test_damage_to_the_record_is_reported(store):
    Ledger(store).note("p", "PAPER_CLOSE", CLOSE)
    store.con.execute("UPDATE experiment_events SET payload = replace(payload, '-1234.5', '9999')")
    assert "record has" in daily_message(store, NOW, False)


def test_telegram_trouble_never_stops_the_desk(store, monkeypatch, tmp_path):
    assert cli.notify(store, Settings(tmp_path)) == []  # not set up: silent
    monkeypatch.setattr(cli, "collect_events", lambda *a: 1 / 0)
    lines = cli.notify(store, Settings(tmp_path, None, KEY, "42"))
    assert "skipped" in lines[0] and KEY not in lines[0]
