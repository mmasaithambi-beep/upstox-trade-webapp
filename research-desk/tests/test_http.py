from types import SimpleNamespace

import pytest

from niftydesk.core.http import EgressBlocked, ReadOnlyHttp, check_url

CANDLES = "https://api.upstox.com/v2/historical-candle/NSE_INDEX%7CNifty%2050/day/2026-12-22/2026-12-22"
NSE = "https://nsearchives.nseindia.com/content/indices/ind_close_all_22122026.csv"


class FakeSession:
    def __init__(self, *statuses):
        self.statuses, self.calls = list(statuses), []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return SimpleNamespace(
            status_code=self.statuses.pop(0), content=b"x", url=url,
            headers={"last-modified": "Tue, 22 Dec 2026 17:50:10 GMT"},
        )


@pytest.mark.parametrize("url", [CANDLES, NSE, "https://api.upstox.com/v2/option/chain"])
def test_market_data_is_allowed(url):
    check_url(url)


@pytest.mark.parametrize("url", [
    "https://api.upstox.com/v2/order/place",
    "https://api-hft.upstox.com/v3/order/place",
    "https://api.upstox.com/v2/user/get-funds-and-margin",
    "https://api.upstox.com/v2/portfolio/long-term-holdings",
    "https://api.upstox.com/v2/login/authorization/token",
    "https://api.upstox.com/v2/historical-candle/../order/place",
    "https://api.upstox.com/v2/historical-candle/%2e%2e/order/place",
    "https://api.upstox.com/v2/historical-candle/%252e%252e/order/place",
    "https://api.upstox.com/v2/option/chain/extra",
    "http://api.upstox.com/v2/option/chain",
    "https://user@api.upstox.com/v2/option/chain",
    "https://api.upstox.com:8443/v2/option/chain",
    "https://api.upstox.com.evil.example/v2/option/chain",
])
def test_everything_else_is_refused_before_connecting(url):
    session = FakeSession()
    with pytest.raises(EgressBlocked):
        ReadOnlyHttp("token", session).get(url)
    assert session.calls == []


def test_client_has_no_write_methods():
    assert [m for m in dir(ReadOnlyHttp) if not m.startswith("_")] == ["get"]


def test_token_goes_only_to_upstox_and_redirects_are_not_followed():
    session = FakeSession(200, 200)
    client = ReadOnlyHttp("secret", session)
    client.get(CANDLES)
    client.get(NSE)
    upstox, nse = (kwargs for _, kwargs in session.calls)
    assert upstox["headers"]["Authorization"] == "Bearer secret"
    assert "Authorization" not in nse["headers"]
    assert not upstox["allow_redirects"] and not nse["allow_redirects"]


def test_retries_rate_limits_but_not_missing_files():
    waits = []
    session = FakeSession(429, 503, 200)
    assert ReadOnlyHttp(session=session, sleep=waits.append).get(NSE).status == 200
    assert waits == [2, 4]
    assert ReadOnlyHttp(session=FakeSession(404)).get(NSE).status == 404
