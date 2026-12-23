"""Summarise the tone of headlines first seen in a time window."""

from __future__ import annotations

from datetime import datetime

import pandas as pd

from ..core.clock import require_aware
from ..core.store import AsOfView
from .collect import normalise
from .tone import VERSION, explain

MIN_HEADLINES = 5  # fewer than this is an anecdote, not a reading


def scored_headlines(view: AsOfView, start: datetime) -> pd.DataFrame:
    """Distinct headlines first seen after `start` and known by `view.at`."""
    d = view.read("news_items")
    # stated_time is only ever used to throw out old stories, never to date one earlier.
    d = d[(d["available_at"] > require_aware(start))
          & ~(d["stated_time"] < start)].sort_values(["available_at", "item_id"])
    d = d.assign(key=d["title"].map(normalise)).drop_duplicates("key")
    tones = d["title"].map(explain)
    return d.assign(kind=[t.kind for t in tones], tone=[t.tone for t in tones],
                    why=[", ".join(t.why) for t in tones]).reset_index(drop=True)


def news_tone(view: AsOfView, start: datetime) -> dict:
    """Tone of drivers and of market recaps, kept apart.

    `driver_tone` is the only figure meant as an input: `recap_tone` restates price.
    Both are None when there are too few headlines.
    """
    d = scored_headlines(view, start)
    out = {"rules": VERSION, "from": start, "to": view.at, "headlines": len(d)}
    for kind in ("driver", "recap"):
        tones = d.loc[d["kind"] == kind, "tone"]
        out[f"{kind}_count"] = len(tones)
        out[f"{kind}_tone"] = round(tones.mean(), 3) if len(tones) >= MIN_HEADLINES else None
    return out
