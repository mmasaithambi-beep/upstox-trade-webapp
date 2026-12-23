"""BTC perpetual funding through CCXT, as a possible gauge of global risk appetite.

NIFTY has no funding rate of its own; `features.py` uses the futures premium instead.
CCXT builds the request, but every byte travels through ReadOnlyHttp, so it obeys the
same GET-only allowlist as the rest of the desk. No API key is ever supplied.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd

from ..core.http import EgressBlocked, Fetched, ReadOnlyHttp
from ..core.store import Store
from ..data.ingest import append

SYMBOL = "BTCUSDT"
START = datetime(2019, 9, 10, tzinfo=timezone.utc)  # when this contract began
PAGE = 1000


def exchange(http: ReadOnlyHttp):
    import ccxt  # optional dependency

    class ReadOnlyBinance(ccxt.binanceusdm):
        last: Fetched | None = None

        def fetch(self, url, method="GET", headers=None, body=None):
            if method != "GET" or body:
                raise EgressBlocked(f"{method} is not allowed")
            self.last = http.get(url)
            if self.last.status != 200:
                raise ConnectionError(f"HTTP {self.last.status}: {self.last.content[:150]!r}")
            return self.parse_json(self.last.content.decode())

    return ReadOnlyBinance()


def update_funding(store: Store, http: ReadOnlyHttp) -> int:
    """Append funding settlements not stored yet. Returns how many were added."""
    client, added = exchange(http), 0
    latest = store.con.execute(
        "SELECT max(funding_time) FROM crypto_funding WHERE symbol = ?", [SYMBOL]).fetchone()[0]
    since = latest + timedelta(minutes=1) if latest else START
    while True:
        rows = client.fapiPublicGetFundingRate(
            {"symbol": SYMBOL, "startTime": int(since.timestamp() * 1000), "limit": PAGE})
        if not rows:
            return added
        df = pd.DataFrame({
            "symbol": SYMBOL,
            "funding_time": pd.to_datetime([int(r["fundingTime"]) for r in rows], unit="ms", utc=True),
            "rate": [float(r["fundingRate"]) for r in rows],
        })
        sha = store.archive("crypto_funding", client.last)
        # Known once settled; one minute allows for publication.
        append(store, "crypto_funding", df, df["funding_time"] + pd.Timedelta(minutes=1), sha)
        added += len(df)
        since = df["funding_time"].max().to_pydatetime() + timedelta(minutes=1)
        if len(rows) < PAGE:
            return added
