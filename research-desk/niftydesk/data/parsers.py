"""Turn raw exchange files into clean tables, or refuse them.

Each parser checks that the file is about the date we asked for and that its
numbers are possible. A file that fails is rejected whole and reported; values
are never repaired or filled in.
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import date

import numpy as np
import pandas as pd

from .schema import TABLES


class BadFile(ValueError):
    """The file's contents cannot be trusted."""


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise BadFile(message)


def _finish(df: pd.DataFrame, table: str) -> pd.DataFrame:
    names = re.findall(r"(\w+) (?:DATE|VARCHAR|DOUBLE|BIGINT|INTEGER|BOOLEAN|TIMESTAMPTZ)",
                       TABLES[table][0])
    df = df[names].reset_index(drop=True)
    _require(len(df) > 0, "no rows")
    _require(not df.duplicated(TABLES[table][1]).any(), "duplicate rows")
    return df


def _read_csv(content: bytes, **kwargs) -> pd.DataFrame:
    df = pd.read_csv(io.BytesIO(content), skipinitialspace=True, **kwargs)
    df.columns = df.columns.str.strip()
    return df


_LEGACY = {
    "SYMBOL": "symbol", "INSTRUMENT": "kind", "TIMESTAMP": "trade_date", "EXPIRY_DT": "expiry",
    "STRIKE_PR": "strike", "OPTION_TYP": "option_type", "OPEN": "open", "HIGH": "high",
    "LOW": "low", "CLOSE": "close", "SETTLE_PR": "settle", "CONTRACTS": "contracts",
    "VAL_INLAKH": "value_inr", "OPEN_INT": "oi_units", "CHG_IN_OI": "oi_change_units",
}
_UDIFF = {
    "TckrSymb": "symbol", "FinInstrmTp": "kind", "TradDt": "trade_date", "XpryDt": "expiry",
    "StrkPric": "strike", "OptnTp": "option_type", "OpnPric": "open", "HghPric": "high",
    "LwPric": "low", "ClsPric": "close", "SttlmPric": "settle", "TtlTradgVol": "contracts",
    "TtlTrfVal": "value_inr", "OpnIntrst": "oi_units", "ChngInOpnIntrst": "oi_change_units",
    "NewBrdLotQty": "lot_size",
}
_KINDS = {"FUTIDX": "FUT", "OPTIDX": "OPT", "IDF": "FUT", "IDO": "OPT"}


def derive_lot_sizes(df: pd.DataFrame) -> pd.Series:
    """Lot size per expiry, for old files that do not state it.

    Turnover = contracts x lot x (strike + premium), and every premium lies between
    the day's low and high, so each contract gives exact limits for the lot. We
    accept a lot only if it is the one multiple of 5 inside the limits, and nearly
    all contracts of that expiry agree. Otherwise it is left unknown.
    """
    t = df[df["contracts"] > 0]
    slack = 1000  # turnover is rounded to 0.01 lakh rupees
    lowest = (t["value_inr"] - slack) / t["contracts"] / (t["strike"] + t["high"])
    highest = (t["value_inr"] + slack) / t["contracts"] / (t["strike"] + t["low"])
    lot = np.ceil(lowest / 5) * 5
    decided = (lot > 0) & (lot <= highest) & (lot + 5 > highest)
    votes = lot[decided].groupby(t["expiry"])
    if not decided.any():
        return pd.Series(dtype=int)
    winner = votes.agg(lambda v: v.mode()[0])
    share = votes.agg(lambda v: (v == v.mode()[0]).mean())
    return winner[share >= 0.95].astype(int)


def parse_fo_bhavcopy(content: bytes, day: date) -> pd.DataFrame:
    """NIFTY rows of an NSE F&O bhavcopy, in either the old or the new format."""
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        df = _read_csv(z.read(z.namelist()[0]))
    legacy = "SYMBOL" in df
    names = _LEGACY if legacy else _UDIFF
    _require(set(names) <= set(df.columns), f"columns missing: {set(names) - set(df.columns)}")
    df = df.rename(columns=names)
    df = df[(df["symbol"].str.strip() == "NIFTY") & df["kind"].isin(_KINDS)].copy()
    _require(len(df) > 0, "no NIFTY contracts")

    df["kind"] = df["kind"].map(_KINDS)
    for column in ("trade_date", "expiry"):
        fmt = "%d-%b-%Y" if legacy else "%Y-%m-%d"
        df[column] = pd.to_datetime(df[column], format=fmt).dt.date
    _require((df["trade_date"] == day).all(), f"file is about another date than {day}")

    future = df["kind"] == "FUT"
    df.loc[future, "strike"] = 0.0
    df.loc[future, "option_type"] = "XX"
    if legacy:
        df["value_inr"] *= 1e5
        df["lot_size"] = df["expiry"].map(derive_lot_sizes(df)).astype("Int64")
    df["lot_derived"] = legacy

    _require(future.any() and (~future).any(), "futures or options missing")
    _require(df.loc[~future, "option_type"].isin(["CE", "PE"]).all(), "unknown option type")
    _require((df["expiry"] >= day).all(), "contract already expired")
    _require((df[["open", "high", "low", "close", "contracts", "oi_units"]] >= 0).all(axis=None),
             "negative or missing value")
    traded = df[df["contracts"] > 0]
    _require((traded["low"] <= traded[["open", "close"]].min(axis=1)).all()
             and (traded["high"] >= traded[["open", "close"]].max(axis=1)).all(),
             "open or close outside the day's range")
    return _finish(df, "fo_daily")


def parse_index_close(content: bytes, day: date) -> pd.DataFrame:
    df = _read_csv(content).rename(columns={
        "Index Name": "name", "Index Date": "trade_date", "Open Index Value": "open",
        "High Index Value": "high", "Low Index Value": "low", "Closing Index Value": "close",
        "P/E": "pe", "P/B": "pb", "Div Yield": "dividend_yield",
    })
    df["name"] = df["name"].str.strip().str.upper()
    df = df[df["name"].isin(["NIFTY 50", "INDIA VIX"])].copy()
    _require(len(df) == 2, "NIFTY 50 or INDIA VIX missing")
    # Three files from April 2023 write the date month-first.
    _require(df["trade_date"].isin([f"{day:%d-%m-%Y}", f"{day:%m-%d-%Y}"]).all(),
             f"file is about another date than {day}")
    df["trade_date"] = day
    for column in ("open", "high", "low", "close", "pe", "pb", "dividend_yield"):
        df[column] = pd.to_numeric(df[column], errors="coerce")  # "-" means not applicable
    _require((df["close"] > 0).all(), "missing or non-positive index close")
    # Two files from 2021 give only a close for VIX. NIFTY must be complete.
    prices = df[(df["name"] == "NIFTY 50") | df["open"].notna()][["open", "high", "low", "close"]]
    _require((prices > 0).all(axis=None), "missing or non-positive index value")
    # Rounding in the source can put a close a fraction outside the range.
    _require((prices["low"] <= prices.min(axis=1) + 0.01).all()
             and (prices["high"] >= prices.max(axis=1) - 0.01).all(), "value outside the day's range")
    return _finish(df, "index_daily")


_PARTICIPANTS = {"client": "CLIENT", "dii": "DII", "fii": "FII", "pro": "PRO", "total": "TOTAL"}


def parse_participant_oi(content: bytes, day: date) -> pd.DataFrame:
    title, _, body = content.partition(b"\n")
    found = re.search(r"as on ([A-Za-z]+)\s+(\d+)\s*,?\s*(\d{4})", title.decode().replace('"', ''))
    _require(found is not None, "no date in the title")
    month, dom, year = found.groups()
    stated = pd.to_datetime(f"{month[:3]} {dom} {year}", format="%b %d %Y").date()
    _require(stated == day, f"file is about {stated}, not {day}")

    df = _read_csv(body)
    names = re.findall(r"(\w+) BIGINT", TABLES["participant_oi"][0])
    _require(df.shape[1] >= 15, "columns missing")
    # Check a few headings so a reordered file cannot be misread silently.
    for position, heading in ((1, "Future Index Long"), (5, "Option Index Call Long"),
                              (8, "Option Index Put Short"), (14, "Total Short Contracts")):
        _require(df.columns[position] == heading, f"unexpected column {df.columns[position]!r}")
    df = df.iloc[:, :15]
    df.columns = ["participant", *names]
    df["participant"] = df["participant"].str.strip().str.lower().map(_PARTICIPANTS)
    _require(set(df["participant"]) == set(_PARTICIPANTS.values()), "participant types missing")
    df["trade_date"] = day
    # Some files hold Indian-style text such as "10,02,064.00".
    df[names] = df[names].apply(
        lambda c: pd.to_numeric(c.astype(str).str.replace(",", ""))).astype("int64")
    parts = df[df["participant"] != "TOTAL"][names].sum()
    total = df[df["participant"] == "TOTAL"][names].iloc[0]
    # NSE's own rounding leaves differences of up to 2 contracts in every year since 2021.
    _require(((parts - total).abs() <= 2).all(), "participants do not add up to the total")
    return _finish(df, "participant_oi")
