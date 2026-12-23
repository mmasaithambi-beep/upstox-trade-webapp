"""Queue messages in the database, then send them. What fails is retried at the next run.

A message is marked sent only after Telegram accepts it, so a crash at the wrong moment can
repeat a message but not lose one.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime

from ..core.store import Store
from .messages import event_message, halt_message

AT_ONCE = 20  # messages per run, well inside Telegram's limits


def _create(store: Store) -> None:
    store.con.execute("""CREATE TABLE IF NOT EXISTS notifications (
        key VARCHAR PRIMARY KEY, text VARCHAR, queued_at TIMESTAMPTZ, sent_at TIMESTAMPTZ);
        CREATE TABLE IF NOT EXISTS notify_cursor (source VARCHAR PRIMARY KEY, seq BIGINT)""")


def _sources(store: Store) -> list[str]:
    known = {r[0] for r in store.con.execute(
        "SELECT table_name FROM information_schema.tables").fetchall()}
    return [t for t in ("experiment_events", "risk_events") if t in known]


def add(store: Store, now: datetime, key: str, text: str) -> None:
    """Queue one message. The same key is never queued twice."""
    _create(store)
    store.con.execute("INSERT INTO notifications VALUES (?, ?, ?, NULL) ON CONFLICT DO NOTHING",
                      [key, text[:4000], now])


def collect_events(store: Store, now: datetime) -> None:
    """Queue messages for new events. The first call only marks the starting point."""
    _create(store)
    first = store.con.execute("SELECT count(*) FROM notify_cursor").fetchone()[0] == 0
    for source in _sources(store):
        row = store.con.execute("SELECT seq FROM notify_cursor WHERE source = ?", [source]).fetchone()
        newest = store.con.execute(f"SELECT coalesce(max(seq), 0) FROM {source}").fetchone()[0]
        since = row[0] if row else (newest if first else 0)
        if source == "experiment_events":
            found = [(seq, event_message(event, json.loads(body))) for seq, event, body in
                     store.con.execute("SELECT seq, event, payload FROM experiment_events "
                                       "WHERE seq > ? AND event LIKE 'PAPER_%' ORDER BY seq",
                                       [since]).fetchall()]
        else:
            found = [(seq, halt_message(note)) for seq, note in store.con.execute(
                "SELECT seq, note FROM risk_events WHERE seq > ? AND kind = 'halt' ORDER BY seq",
                [since]).fetchall()]
        for seq, text in found:
            if text:
                add(store, now, f"{source}:{seq}", text)
        store.con.execute("INSERT OR REPLACE INTO notify_cursor VALUES (?, ?)", [source, newest])


def deliver(store: Store, now: Callable[[], datetime], send: Callable[[str], None]) -> list[str]:
    """Send what is waiting, oldest first. Returns lines for the log."""
    _create(store)
    waiting = store.con.execute("SELECT key, text FROM notifications WHERE sent_at IS NULL "
                                "ORDER BY queued_at, key LIMIT ?", [AT_ONCE]).fetchall()
    sent = 0
    for key, text in waiting:
        try:
            send(text)
        except ConnectionError as e:
            return [f"telegram: sent {sent}, {len(waiting) - sent} waiting: {e}"]
        store.con.execute("UPDATE notifications SET sent_at = ? WHERE key = ?", [now(), key])
        sent += 1
    return [f"telegram: sent {sent}"] if sent else []
