"""Live snapshots from Upstox: index bars (no token) and the option chain (token)."""

from __future__ import annotations

import gzip
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import pandas as pd

from ..core.clock import IST, derivatives_session
from ..core.http import Fetched, ReadOnlyHttp
from ..core.store import Store
from .ingest import append
from .parsers import BadFile, _finish

UPSTOX = "https://api.upstox.com/v2"
INSTRUMENTS = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
INDICES = {"NIFTY 50": "NSE_INDEX%7CNifty%2050", "INDIA VIX": "NSE_INDEX%7CIndia%20VIX"}

CLOSING_AUCTION_START = date(2026, 8, 3)


def bar_known_at(start: datetime) -> datetime:
    """When a 1-minute bar is safe to use.

    Since August 2026 the last bars carry the closing-auction price, which is only
    settled by about 15:45, so bars from 15:30 on are held back until then.
    """
    start = start.astimezone(IST)
    end = start + timedelta(minutes=1)
    if start.date() >= CLOSING_AUCTION_START and start.time() >= time(15, 30):
        return max(end, datetime.combine(start.date(), time(15, 45), IST))
    return end


def parse_index_bars(name: str, f: Fetched) -> pd.DataFrame:
    """Completed bars only: the bar still in progress would leak a changing price."""
    rows = [
        (name, datetime.fromisoformat(c[0]), *map(float, c[1:5]))
        for c in json.loads(f.content)["data"]["candles"]
    ]
    df = pd.DataFrame(rows, columns=["name", "bar_start", "open", "high", "low", "close"])
    df["available_at"] = [bar_known_at(t) for t in df["bar_start"]]
    return df[[t <= f.fetched_at for t in df["available_at"]]].reset_index(drop=True)


def store_index_bars(store: Store, name: str, f: Fetched) -> int:
    """Add new bars. A bar whose values changed is stored as a later correction."""
    df = parse_index_bars(name, f)
    if df.empty:
        return 0
    sha = store.archive("index_bars", f, compress=True)
    store.con.register("bars", df)
    before = store.con.execute("SELECT count(*) FROM index_bars").fetchone()[0]
    store.con.execute(
        """INSERT INTO index_bars BY NAME
           SELECT b.* REPLACE (CASE WHEN old.name IS NULL THEN b.available_at ELSE ? END
                               AS available_at), ? AS source_sha256
           FROM bars b
           LEFT JOIN (SELECT * FROM index_bars QUALIFY row_number() OVER
                      (PARTITION BY name, bar_start ORDER BY available_at DESC) = 1) old
             ON old.name = b.name AND old.bar_start = b.bar_start
           WHERE old.name IS NULL
              OR (old.open, old.high, old.low, old.close) <> (b.open, b.high, b.low, b.close)""",
        [f.fetched_at, sha],
    )
    store.con.unregister("bars")
    return store.con.execute("SELECT count(*) FROM index_bars").fetchone()[0] - before


def nifty_expiries(http: ReadOnlyHttp, today: date) -> list[date]:
    """Listed expiries, read from the instrument list and never computed."""
    f = http.get(INSTRUMENTS)
    if f.status != 200:
        raise ConnectionError(f"instrument list: HTTP {f.status}")
    found = {
        datetime.fromtimestamp(i["expiry"] / 1000, IST).date()
        for i in json.loads(gzip.decompress(f.content))
        if i.get("underlying_key") == "NSE_INDEX|Nifty 50" and i["instrument_type"] in ("CE", "PE")
    }
    return sorted(d for d in found if d >= today)


def market_is_open(f: Fetched) -> bool:
    """Whether NIFTY is ticking: its newest bar began within the last 5 minutes.

    Uses the data instead of a timetable, so holidays and special sessions work.
    """
    starts = [datetime.fromisoformat(c[0]) for c in json.loads(f.content)["data"]["candles"]]
    return bool(starts) and f.fetched_at - max(starts) < timedelta(minutes=5)


def parse_option_chain(f: Fetched, expiry: date, market_open: bool) -> pd.DataFrame:
    """Upstox reports volume in units (hence `volume_units`); NSE's daily files use
    contracts. On 23 Dec 2026 the two agreed exactly after dividing by the lot size."""
    rows = []
    for item in json.loads(f.content)["data"]:
        if item["expiry"] != expiry.isoformat():
            raise BadFile(f"chain is for {item['expiry']}, not {expiry}")
        for side, option_type in (("call_options", "CE"), ("put_options", "PE")):
            quote = (item.get(side) or {}).get("market_data")
            if not quote:
                continue
            greeks = item[side].get("option_greeks") or {}
            rows.append({
                "snapshot_at": f.fetched_at, "market_open": market_open, "expiry": expiry, "strike": item["strike_price"],
                "option_type": option_type, "spot": item["underlying_spot_price"],
                "ltp": quote["ltp"], "bid": quote["bid_price"], "bid_qty": quote["bid_qty"],
                "ask": quote["ask_price"], "ask_qty": quote["ask_qty"],
                "volume_units": quote["volume"], "oi_units": quote["oi"],
                **{g: greeks.get(g) for g in ("iv", "delta", "gamma", "theta", "vega")},
            })
    if not rows:
        raise BadFile("empty option chain")
    return _finish(pd.DataFrame(rows), "option_chain")


def snapshot(store: Store, http: ReadOnlyHttp, expiries: int = 3) -> tuple[bool, list[str]]:
    """Collect what is available now. Returns (market open?, one line per item)."""
    lines, is_open = [], False
    for name, key in INDICES.items():
        f = http.get(f"{UPSTOX}/historical-candle/intraday/{key}/1minute")
        if f.status != 200:
            lines.append(f"{name}: HTTP {f.status}")
            continue
        if name == "NIFTY 50":
            is_open = market_is_open(f)
        added = store_index_bars(store, name, f)
        last = store.con.execute(
            "SELECT bar_start, close FROM index_bars WHERE name = ? "
            "ORDER BY bar_start DESC, available_at DESC LIMIT 1", [name]).fetchone()
        lines.append(f"{name}: {last[1]} (bar {last[0]:%d %b %H:%M}), {added} new bars"
                     if last else f"{name}: no completed bars today")

    for expiry in nifty_expiries(http, datetime.now(IST).date())[:expiries]:
        f = http.get(f"{UPSTOX}/option/chain", params={
            "instrument_key": "NSE_INDEX|Nifty 50", "expiry_date": expiry.isoformat()})
        if f.status in (401, 403):
            lines.append(f"option chain: HTTP {f.status}, needs an Upstox Analytics Token")
            break
        if f.status != 200:
            lines.append(f"option chain {expiry}: HTTP {f.status}")
            continue
        df = parse_option_chain(f, expiry, is_open)
        sha = store.archive("option_chain", f, compress=True)
        append(store, "option_chain", df, f.fetched_at, sha)
        two_sided = ((df["bid"] > 0) & (df["ask"] > 0)).sum()
        lines.append(f"option chain {expiry}: {len(df)} options, {two_sided} with bid and ask"
                     + ("" if is_open else " (market closed: not tradable)"))
    return is_open, lines


@dataclass(frozen=True)
class Quote:
    bid: float
    bid_qty: int
    ask: float
    ask_qty: int
    volume: int  # units traded today

    @property
    def usable(self) -> bool:
        return 0 < self.bid <= self.ask

    def closable(self, side: int) -> bool:
        """Can a position of this side be closed? A bought option nobody bids for is
        worthless and can be given up at zero."""
        return self.usable or (side > 0 and self.bid == 0 < self.ask)

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2

    def price(self, side: int) -> float:
        """What buying (+1) costs or selling (-1) fetches right now."""
        return self.ask if side > 0 else self.bid

    def size(self, side: int) -> int:
        return self.ask_qty if side > 0 else self.bid_qty


def latest_quotes(store: Store, now: datetime, max_age: timedelta = timedelta(minutes=4)
                  ) -> dict[tuple[date, str, float], Quote]:
    """(expiry, option type, strike) -> newest quote, only fresh ones from an open market."""
    rows = store.con.execute("""
        SELECT expiry, option_type, strike, coalesce(bid, 0), coalesce(bid_qty, 0),
               coalesce(ask, 0), coalesce(ask_qty, 0), coalesce(volume_units, 0)
        FROM option_chain WHERE market_open AND snapshot_at BETWEEN ? AND ?
        QUALIFY row_number() OVER (PARTITION BY expiry, option_type, strike
                                   ORDER BY snapshot_at DESC) = 1""",
        [now - max_age, now]).fetchall()
    return {(e, t, k): Quote(*rest) for e, t, k, *rest in rows}


def exchange_calendar(http: ReadOnlyHttp) -> Callable[[date], tuple[datetime, datetime] | None]:
    """A function giving a day's NSE derivatives hours, or None when closed.

    From Upstox's public calendar, which knows holidays and special sessions. Holidays of the
    next year appear only once NSE has announced them.
    """
    known: dict[date, tuple[datetime, datetime] | None] = {}

    def hours(day: date) -> tuple[datetime, datetime] | None:
        if day not in known:
            f = http.get(f"{UPSTOX}/market/timings/{day}")
            if f.status != 200:
                raise ConnectionError(f"exchange calendar: HTTP {f.status}")
            known[day] = None
            for row in json.loads(f.content)["data"]:
                if row["exchange"] == "NFO":
                    start, end = (datetime.fromtimestamp(row[k] / 1000, IST)
                                  for k in ("start_time", "end_time"))
                    # It lists 15:45 on normal days; trading stops at 15:40.
                    known[day] = start, min(end, derivatives_session(day)[1])
        return known[day]

    return hours
