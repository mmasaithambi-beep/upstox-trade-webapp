"""Could the best of many worthless strategies have looked this good?

A bootstrap "reality check". Each strategy's monthly results are shifted to average zero, so
none has an edge. Months are then redrawn at random thousands of times, the same months for
every strategy so that similar strategies stay similar.

The best score of each draw is noted, and a real strategy's p-value is how often that lucky
best reaches its score.

Two methods that find real edges more easily were measured on this desk's own strategies and
rejected: comparing each strategy with its own lucky scores first ("min-p") passed worthless
sets 26% of the time, and a fixed scale (as in Hansen's SPA test) 32%, against 3-6% for this
one at a 5% limit. Option results are lopsided, and those methods trust samples in which the
rare big loss happens to be missing.

It cannot foresee a kind of loss that never happened in the data.
"""

from __future__ import annotations

import numpy as np

BLOCK = 3  # months drawn together, because good and bad spells cluster


def _score(x: np.ndarray) -> np.ndarray:
    """t-score over the months axis (second to last)."""
    spread = x.std(axis=-2, ddof=1)
    mean = x.mean(axis=-2)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(spread > 0, mean / spread * np.sqrt(x.shape[-2]), 0.0)


def luck_test(months: np.ndarray, draws: int = 5000, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """(t-scores, p-values allowing for every column tried). Rows are months."""
    n = len(months)
    scores = _score(months)
    centred = months - months.mean(axis=0)
    rng = np.random.default_rng(seed)
    best = []
    for size in [500] * (draws // 500) + [draws % 500] * (draws % 500 > 0):
        starts = rng.integers(0, n, (size, -(-n // BLOCK)))
        picks = ((starts[..., None] + np.arange(BLOCK)) % n).reshape(size, -1)[:, :n]
        best.append(_score(centred[picks]).max(axis=1))
    lucky = np.concatenate(best)
    p = (1 + (lucky[:, None] >= scores).sum(axis=0)) / (1 + len(lucky))
    return scores, p
