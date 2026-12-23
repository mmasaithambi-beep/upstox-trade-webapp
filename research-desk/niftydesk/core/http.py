"""The desk's only door to the network.

Market data is fetched with GET, over HTTPS, from an explicit list of host and
path patterns. Everything else is refused *before* a connection is opened.
Order, funds, portfolio and profile endpoints are not on the list, so the desk
cannot reach them even if it is handed a token that could.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import requests

UPSTOX_HOST = "api.upstox.com"

ALLOWED: dict[str, tuple[str, ...]] = {
    "nsearchives.nseindia.com": (r"/content/[\w./-]+",),
    UPSTOX_HOST: (
        r"/v[23]/historical-candle/.+",
        r"/v[23]/market-quote/.+",
        r"/v2/option/(chain|contract)",
        r"/v2/market/(holidays|timings)(/[\d-]+)?",
    ),
    "assets.upstox.com": (r"/market-quote/instruments/.+",),
    "news.google.com": (r"/rss/search",),
    "fapi.binance.com": (r"/fapi/v1/fundingRate",),  # public history, no account
}


class EgressBlocked(PermissionError):
    """The request is not on the read-only allowlist."""


@dataclass(frozen=True)
class Fetched:
    url: str
    status: int
    content: bytes
    fetched_at: datetime
    last_modified: datetime | None

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


def check_url(url: str) -> str:
    """Return the host if `url` is allowed, otherwise raise EgressBlocked."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or parts.netloc != host:
        raise EgressBlocked(f"only plain https://host URLs are allowed: {url}")
    # Reject path tricks that a server might resolve to a different endpoint.
    if re.search(r"\.\.|//|\\|%2e|%2f|%5c|%25", parts.path, re.IGNORECASE):
        raise EgressBlocked(f"ambiguous path: {url}")
    if not any(re.fullmatch(p, parts.path) for p in ALLOWED.get(host, ())):
        raise EgressBlocked(f"not on the read-only allowlist: {host}{parts.path}")
    return host


class ReadOnlyHttp:
    """GET-only client. It deliberately has no post, put or delete method."""

    def __init__(self, upstox_token: str | None = None, session=None, sleep=time.sleep):
        self._token = upstox_token
        self._session = session or requests.Session()
        self._sleep = sleep

    def get(self, url: str, params: dict | None = None, attempts: int = 3) -> Fetched:
        host = check_url(url)
        headers = {"User-Agent": "Mozilla/5.0", "Accept": "*/*"}
        if host == UPSTOX_HOST and self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        for attempt in range(1, attempts + 1):
            last = attempt == attempts
            try:
                # Redirects are not followed: a redirect could leave the allowlist.
                r = self._session.get(
                    url, params=params, headers=headers, timeout=40, allow_redirects=False
                )
            except requests.RequestException:
                if last:
                    raise
            else:
                if last or not (r.status_code == 429 or r.status_code >= 500):
                    break
            self._sleep(2**attempt)
        modified = r.headers.get("last-modified")
        return Fetched(
            url=r.url or url,
            status=r.status_code,
            content=r.content,
            fetched_at=datetime.now(timezone.utc),
            last_modified=parsedate_to_datetime(modified) if modified else None,
        )
