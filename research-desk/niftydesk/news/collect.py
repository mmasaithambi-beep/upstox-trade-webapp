"""Collect headlines from Google News RSS.

A headline counts from the moment WE first saw it. The feed's own publication date is
stored but never trusted: old articles are sometimes re-dated and served as new.
"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

import pandas as pd

from ..core.http import Fetched, ReadOnlyHttp
from ..core.store import Store

FEED = "https://news.google.com/rss/search"
QUERIES = (
    "Nifty 50", "Sensex Nifty stock market", "FII DII Indian stock market",
    "RBI monetary policy rupee", "India economy inflation GDP", "crude oil price India",
    "US Federal Reserve markets",
)


def normalise(title: str) -> str:
    """Lower-case words only, so copies of a story by several sites compare equal."""
    return " ".join(re.findall(r"\w+", title.lower()))


def parse_feed(f: Fetched) -> pd.DataFrame:
    rows = []
    for item in ET.fromstring(f.content).iter("item"):
        source = (item.findtext("source") or "").strip()
        title = " ".join((item.findtext("title") or "").split())
        title = title.removesuffix(f" - {source}").strip()
        guid = item.findtext("guid") or item.findtext("link")
        if not title or not guid:
            continue
        stated = item.findtext("pubDate")
        rows.append({
            "item_id": hashlib.sha256(guid.encode()).hexdigest()[:24], "title": title,
            "source": source, "stated_time": parsedate_to_datetime(stated) if stated else None,
        })
    return pd.DataFrame(rows, columns=["item_id", "title", "source", "stated_time"])


def fetch_news(http: ReadOnlyHttp) -> list[tuple[str, Fetched]]:
    """Download every search. Call it before opening the database, which only one program
    can use at a time: a slow connection must not keep the quote collector out."""
    return [(query, http.get(FEED, params={
        "q": f"{query} when:1d", "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})) for query in QUERIES]


def update_news(store: Store, feeds: list[tuple[str, Fetched]]) -> list[str]:
    """Store headlines not seen before. Returns one line per query, for display."""
    lines = []
    for query, f in feeds:
        if f.status != 200:
            lines.append(f"{query}: HTTP {f.status}")
            continue
        items = parse_feed(f).drop_duplicates("item_id")
        seen = {r[0] for r in store.con.execute("SELECT item_id FROM news_items").fetchall()}
        new = items[~items["item_id"].isin(seen)]
        if len(new):
            sha = store.archive("news", f, compress=True)
            store.con.register("new_items", new.assign(available_at=f.fetched_at, source_sha256=sha))
            store.con.execute("INSERT INTO news_items BY NAME SELECT * FROM new_items")
            store.con.unregister("new_items")
        lines.append(f"{query}: {len(items)} headlines, {len(new)} new")
    return lines
