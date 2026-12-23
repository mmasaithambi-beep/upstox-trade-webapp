"""Score each measure against its own recent past.

score = (today - median of earlier days) / (1.4826 x median absolute deviation)

Median-based, so one crash does not make later shocks look normal. The comparison
window ends the day before, so a day never takes part in judging itself.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ..core.store import AsOfView, Store
from .features import SPLIT_BY_EXPIRY, daily_features

WINDOW = 60          # earlier days to compare with
EXPIRY_WINDOW = 26   # earlier expiry days (about half a year)
MIN_HISTORY = 20
THRESHOLD = 3.5


def _score(g: pd.DataFrame, window: int) -> pd.DataFrame:
    g = g.sort_values("trade_date")
    x, known = g["value"].to_numpy(), list(g["available_at"])
    usual, score, available = np.full(len(x), np.nan), np.full(len(x), np.nan), []
    for i in range(len(x)):
        start = max(0, i - window)
        # A score is known only once every day it was compared with is known too.
        available.append(max(known[start:i + 1]))
        if i < MIN_HISTORY:
            continue
        past = x[start:i]
        usual[i] = np.median(past)
        spread = 1.4826 * np.median(np.abs(past - usual[i]))
        if spread > 0:
            score[i] = (x[i] - usual[i]) / spread
    return g.assign(usual=usual, score=score, available_at=available)


def score_features(features: pd.DataFrame) -> pd.DataFrame:
    """Add usual, score and flagged. Days without enough history are left out."""
    parts = []
    for name, g in features.groupby("feature"):
        if name in SPLIT_BY_EXPIRY:
            parts.append(_score(g[~g["is_expiry"]], WINDOW))
            parts.append(_score(g[g["is_expiry"]], EXPIRY_WINDOW))
        else:
            parts.append(_score(g, WINDOW))
    out = pd.concat([p for p in parts if len(p)]).dropna(subset=["score"])
    out["flagged"] = out["score"].abs() >= THRESHOLD
    columns = ["trade_date", "feature", "value", "usual", "score", "flagged", "available_at"]
    return out.sort_values(["trade_date", "feature"])[columns].reset_index(drop=True)


def detect(view: AsOfView) -> pd.DataFrame:
    return score_features(daily_features(view))


def save_scores(store: Store, scores: pd.DataFrame) -> None:
    """Replace the stored scores (they are always fully recomputed)."""
    store.con.register("scores", scores)
    store.con.execute("BEGIN")
    store.con.execute("DELETE FROM anomaly_scores")
    store.con.execute("INSERT INTO anomaly_scores BY NAME SELECT * FROM scores")
    store.con.execute("COMMIT")
    store.con.unregister("scores")
