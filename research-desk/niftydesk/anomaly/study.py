"""Do anomalies tell us anything about the next session? A recorded experiment.

For each measure and direction, compare the session after a flag with the session
after an ordinary day:

* direction: NIFTY's open-to-close return, %
* size: the absolute return divided by the move India VIX implied

This is not a trading strategy: no positions, no costs, no profit figures.

The p-value comes from sliding the flags along the calendar by every possible offset
and counting how often chance alignment does as well. This keeps flags as clustered
as they really are. Because many combinations are tried at once, p-values are then
adjusted (Benjamini-Hochberg) into q-values.

`gap_calm` and `p_calm` repeat the test without the 2020 crash. A result that needs
the crash describes one event, not a pattern. This check was added after the first run
showed exactly that, which is why the ledger holds a run without it.
"""

from __future__ import annotations

import json
from datetime import datetime, time
from pathlib import Path

import numpy as np
import pandas as pd

from ..core.clock import HOLDOUT_START, IST, OPEN, SHORT_SESSIONS
from ..core.experiments import Ledger
from ..core.store import Store
from . import detect as detector

MIN_EVENTS = 15
Q_LIMIT = 0.10
CRASH = ("2020-02-15", "2020-06-30")
PIT_SOURCES = ("fo_daily", "index_daily", "participant_oi", "crypto_funding")


def outcomes(index: pd.DataFrame) -> pd.DataFrame:
    """What happened in the session after each day. `index` is index_daily."""
    nifty = index[index["name"] == "NIFTY 50"].set_index("trade_date").sort_index()
    vix = index[index["name"] == "INDIA VIX"].set_index("trade_date")["close"]
    d = pd.DataFrame({"next_day": nifty.index.to_series().shift(-1)})
    d["direction"] = (100 * (nifty["close"] / nifty["open"] - 1)).shift(-1)
    d["size"] = d["direction"].abs() / (vix.reindex(d.index) / np.sqrt(252))
    short = pd.to_datetime(sorted(SHORT_SESSIONS))
    return d[d["next_day"].notna() & ~d["next_day"].isin(short)]


def shift_test(flags: np.ndarray, outcome: np.ndarray) -> tuple[float, float]:
    """Mean outcome after flags minus after other days, and its two-sided p-value."""
    n, k = len(flags), int(flags.sum())
    total = outcome.sum()
    sums = np.array([outcome[np.roll(flags, s)].sum() for s in range(n)])
    gaps = sums / k - (total - sums) / (n - k)
    # Offset 0 is the real alignment; it counts, so p can never be zero.
    return float(gaps[0]), float(np.mean(np.abs(gaps) >= abs(gaps[0]) - 1e-12))


def adjust(p: pd.Series) -> pd.Series:
    """Benjamini-Hochberg q-values."""
    ordered = p.sort_values(ascending=False)
    ranks = np.arange(len(p), 0, -1)
    return (ordered * len(p) / ranks).cummin().clip(upper=1).reindex(p.index)


def event_study(scores: pd.DataFrame, after: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for feature, s in scores.groupby("feature"):
        d = s.set_index("trade_date").join(after, how="inner").dropna(subset=["direction", "size"])
        # Keep only scores that were really known when the next session opened.
        opens = pd.DatetimeIndex(d["next_day"]).tz_localize(IST) + pd.Timedelta(
            hours=OPEN.hour, minutes=OPEN.minute)
        d = d[pd.DatetimeIndex(d["available_at"]).tz_convert(IST) <= opens]
        for side, flags in (("high", d["score"] >= detector.THRESHOLD),
                            ("low", d["score"] <= -detector.THRESHOLD)):
            for outcome in ("direction", "size"):
                row = {"feature": feature, "side": side, "outcome": outcome,
                       "days": len(d), "events": int(flags.sum())}
                if row["events"] >= MIN_EVENTS:
                    x = d[outcome].to_numpy()
                    row["after_flag"] = x[flags].mean()
                    row["after_other"] = x[~flags].mean()
                    row["gap"], row["p"] = shift_test(flags.to_numpy(), x)
                    calm = ((d.index < CRASH[0]) | (d.index > CRASH[1]))
                    if 0 < flags[calm].sum() < calm.sum():
                        row["gap_calm"], row["p_calm"] = shift_test(flags[calm].to_numpy(), x[calm])
                rows.append(row)
    out = pd.DataFrame(rows).reindex(columns=[
        "feature", "side", "outcome", "days", "events", "after_flag", "after_other", "gap", "p",
        "gap_calm", "p_calm"])
    out["q"] = adjust(out["p"].dropna()).reindex(out.index)
    return out


def passes(results: pd.DataFrame) -> pd.Series:
    """Significant after adjustment, and still visible without the 2020 crash."""
    return (results["q"] <= Q_LIMIT) & (results["p_calm"] <= 0.05)


def run_study(store: Store, evidence_dir: Path) -> tuple[pd.DataFrame, str]:
    """Run on data before the holdout and record it. Returns (results, experiment id)."""
    view = store.as_of(datetime.combine(HOLDOUT_START, time(), IST))
    shas = set()
    for table in PIT_SOURCES:
        shas |= {r[0] for r in store.con.execute(
            f"SELECT DISTINCT source_sha256 FROM {table} WHERE available_at <= ?", [view.at]
        ).fetchall()}
    params = {"window": detector.WINDOW, "expiry_window": detector.EXPIRY_WINDOW,
              "threshold": detector.THRESHOLD, "min_events": MIN_EVENTS,
              "data_before": HOLDOUT_START.isoformat(), "crash_excluded": CRASH}
    with Ledger(store).run(
        "anomaly_event_study", "Flagged days are followed by an unusual next session",
        params, [store.manifest(shas)],
    ) as run:
        results = event_study(detector.detect(view), outcomes(view.read("index_daily")))
        evidence_dir.mkdir(parents=True, exist_ok=True)
        path = evidence_dir / f"{run.id}.csv"
        results.to_csv(path, index=False)
        tested = results.dropna(subset=["p"])
        run.finish({
            "tests": len(tested), "too_few_events": len(results) - len(tested),
            "below_q_limit": int((tested["q"] <= Q_LIMIT).sum()),
            "also_without_crash": int(passes(tested).sum()),
            "rows": json.loads(tested.to_json(orient="records")),
        }, path)
    return results, run.id
