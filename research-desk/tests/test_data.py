"""Component 1. Figures are small made-up samples in the exchanges' real layouts."""

import io
import json
import zipfile
from datetime import date, datetime, timezone

import pandas as pd
import pytest

from niftydesk.core.clock import IST
from niftydesk.core.http import Fetched, check_url
from niftydesk.data import ingest as ing
from niftydesk.data.audit import audit
from niftydesk.data.live import (
    market_is_open, parse_index_bars, parse_option_chain, store_index_bars,
)
from niftydesk.data.parsers import (
    BadFile, parse_fo_bhavcopy, parse_index_close, parse_participant_oi,
)
from niftydesk.data.schema import create_tables

DAY = date(2023, 1, 2)


def zipped(text):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("f.csv", text)
    return buffer.getvalue()


def legacy(close=100, stamp="02-JAN-2023", extra=""):
    # Turnover = 20 contracts x lot 50 x (18000 + 100) = 181 lakh
    return zipped(
        "INSTRUMENT,SYMBOL,EXPIRY_DT,STRIKE_PR,OPTION_TYP,OPEN,HIGH,LOW,CLOSE,SETTLE_PR,"
        "CONTRACTS,VAL_INLAKH,OPEN_INT,CHG_IN_OI,TIMESTAMP,\n"
        f"FUTIDX,NIFTY,25-Jan-2023,0,XX,18200,18300,18100,18250,18250,100,910,5000,50,{stamp},\n"
        f"OPTIDX,NIFTY,05-Jan-2023,18000,CE,100,110,90,{close},100,20,181,500,-50,{stamp},\n"
        f"OPTIDX,NIFTY,26-Jan-2023,18000,PE,0,0,0,80,80,0,0,0,0,{stamp},\n"
        f"OPTIDX,BANKNIFTY,05-Jan-2023,43000,CE,1,1,1,1,1,1,1,1,1,{stamp},\n{extra}"
    )


def udiff():
    return zipped(
        "TradDt,FinInstrmTp,TckrSymb,XpryDt,StrkPric,OptnTp,OpnPric,HghPric,LwPric,ClsPric,"
        "SttlmPric,TtlTradgVol,TtlTrfVal,OpnIntrst,ChngInOpnIntrst,NewBrdLotQty\n"
        "2026-12-22,IDF,NIFTY,2026-12-29,,,25608,25630,25301.1,25499.9,25499.9,44371,7e10,650,65,65\n"
        "2026-12-22,IDO,NIFTY,2026-12-29,25500.00,CE,200.1,241.15,88,148.9,148.9,792,1e9,130,65,65\n"
    )


def index_csv(day="02-01-2023", close="18197.45"):
    return (
        "Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,"
        "Closing Index Value,Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield\n"
        f"Nifty 50,{day},18131.7,18215.15,18086.5,{close},92,.5,1,1,21.9,4.3,1.3\n"
        f"India VIX,{day},14.87,15.5,14.1,14.68,-.1,-1,-,-,-,-,-\n"
    ).encode()


def participants(title='""Participant wise Open Interest (no. of contracts) in Equity Derivatives '
                       'as on Jan 02,2023"",,', total=10):
    heads = ("Client Type,Future Index Long,Future Index Short,Future Stock Long,"
             "Future Stock Short       ,Option Index Call Long,Option Index Put Long,"
             "Option Index Call Short,Option Index Put Short,Option Stock Call Long,"
             "Option Stock Put Long,Option Stock Call Short,Option Stock Put Short,"
             "Total Long Contracts      ,Total Short Contracts")
    rows = [f"{who}," + ",".join([str(n)] * 14)
            for who, n in (("Client", 1), ("DII", 2), ("FII", 3), ("Pro", 4), ("TOTAL", total))]
    return "\n".join([title, heads, *rows]).encode()


def fetched(content, status=200, at=None, modified=None):
    return Fetched("https://x/f", status, content, at or datetime.now(timezone.utc), modified)


@pytest.fixture
def db(store):
    create_tables(store)
    return store


# --- parsing ---------------------------------------------------------------

def test_old_format_and_derived_lot_size():
    df = parse_fo_bhavcopy(legacy(), DAY)
    assert len(df) == 3  # NIFTY only
    call = df[df.option_type == "CE"].iloc[0]
    assert (call.strike, call.close, call.expiry) == (18000, 100, date(2023, 1, 5))
    assert call.value_inr == pytest.approx(181e5)
    assert call.lot_size == 50 and call.lot_derived
    assert pd.isna(df[df.option_type == "PE"].iloc[0].lot_size)  # untraded: unknown, not guessed


def test_lot_size_is_unknown_when_contracts_disagree():
    # A second strike whose turnover implies a lot of 75 instead of 50.
    odd = "OPTIDX,NIFTY,05-Jan-2023,17000,CE,1000,1010,990,1000,1000,20,270,500,0,02-JAN-2023,\n"
    df = parse_fo_bhavcopy(legacy(extra=odd), DAY)
    assert df[df.expiry == date(2023, 1, 5)].lot_size.isna().all()


def test_new_format():
    df = parse_fo_bhavcopy(udiff(), date(2026, 12, 22))
    assert df.kind.tolist() == ["FUT", "OPT"]
    assert df.strike.tolist() == [0, 25500]
    assert df.lot_size.tolist() == [65, 65] and not df.lot_derived.any()


@pytest.mark.parametrize("content, reason", [
    (legacy(stamp="03-JAN-2023"), "another date"),
    (legacy(close=111), "outside the day's range"),
    (legacy(extra="OPTIDX,NIFTY,05-Jan-2023,18000,CE,100,110,90,100,100,20,181,500,-50,02-JAN-2023,\n"),
     "duplicate"),
    (legacy(extra="OPTIDX,NIFTY,29-Dec-2022,18000,CE,1,1,1,1,1,1,1,1,1,02-JAN-2023,\n"), "expired"),
    (zipped("a,b\n1,2\n"), "columns missing"),
])
def test_bad_bhavcopies_are_refused(content, reason):
    with pytest.raises(BadFile, match=reason):
        parse_fo_bhavcopy(content, DAY)


def test_index_file():
    df = parse_index_close(index_csv(), DAY).set_index("name")
    assert df.loc["NIFTY 50", "close"] == 18197.45
    assert df.loc["INDIA VIX", "close"] == 14.68 and pd.isna(df.loc["INDIA VIX", "pe"])
    with pytest.raises(BadFile, match="another date"):
        parse_index_close(index_csv(day="03-01-2023"), DAY)
    with pytest.raises(BadFile):
        parse_index_close(index_csv(close="-"), DAY)


def test_index_file_quirks():
    april = date(2023, 4, 6)
    assert len(parse_index_close(index_csv(day="04-06-2023"), april)) == 2  # month-first
    vix_close_only = index_csv().replace(b"14.87,15.5,14.1,", b"-,-,-,")
    df = parse_index_close(vix_close_only, DAY).set_index("name")
    assert pd.isna(df.loc["INDIA VIX", "open"]) and df.loc["INDIA VIX", "close"] == 14.68
    with pytest.raises(BadFile):
        parse_index_close(index_csv().replace(b"18131.7,", b"-,"), DAY)


@pytest.mark.parametrize("stated", [
    '"as on January 02, 2023",,', "as on Jan 02 2023,,", '""as on Jan 02,2023"",,',
    'as on Jan 02,"2023"""",,'])
def test_participant_titles_seen_over_the_years(stated):
    df = parse_participant_oi(participants(stated), DAY).set_index("participant")
    assert df.loc["FII", "put_index_short"] == 3


def test_participant_number_quirks():
    content = participants(total=12).replace(b"FII,3,", b'FII,"10,02,064.00",')
    content = content.replace(b"TOTAL,12,", b"TOTAL,1002071,")
    df = parse_participant_oi(content, DAY).set_index("participant")
    assert df.loc["FII", "fut_index_long"] == 1002064


def test_bad_participant_files_are_refused():
    with pytest.raises(BadFile, match="add up"):
        parse_participant_oi(participants(total=13), DAY)
    with pytest.raises(BadFile, match="about 2023-01-03"):
        parse_participant_oi(participants("as on Jan 03,2023"), DAY)


# --- storing ---------------------------------------------------------------

def test_file_addresses():
    assert ing.fo_urls(DAY) == [
        "https://nsearchives.nseindia.com/content/historical/DERIVATIVES/2023/JAN/"
        "fo02JAN2023bhav.csv.zip"]
    assert len(ing.fo_urls(date(2024, 3, 1))) == 2
    for _, urls, _ in ing.DATASETS.values():
        for url in urls(date(2024, 3, 1)):
            check_url(url)


def test_todays_close_is_hidden_until_published(db):
    assert ing.store_file(db, "index_close", DAY, fetched(index_csv())) == "loaded"
    during = db.as_of(datetime(2023, 1, 2, 15, 30, tzinfo=IST))
    after = db.as_of(datetime(2023, 1, 3, 9, 15, tzinfo=IST))
    assert during.read("index_daily").empty
    assert len(after.read("index_daily", name="NIFTY 50")) == 1


def test_correction_applies_only_from_when_we_saw_it(db):
    ing.store_file(db, "index_close", DAY, fetched(index_csv()))
    seen = datetime(2023, 1, 5, 10, tzinfo=IST)
    fixed = fetched(index_csv(close="18200"), at=seen)
    assert ing.store_file(db, "index_close", DAY, fixed) == "corrected"
    assert ing.store_file(db, "index_close", DAY, fixed) == "unchanged"

    def close(day):
        view = db.as_of(datetime(2023, 1, day, 12, tzinfo=IST))
        return view.read("index_daily", since=DAY, name="NIFTY 50")["close"].tolist()

    assert close(4) == [18197.45] and close(6) == [18200]


def test_rebuild_reproduces_tables_and_corrections(db):
    db.con.execute("INSERT INTO trading_days VALUES (?, 18197.45)", [DAY])
    url = ing.DATASETS["index_close"][1](DAY)[0]
    for close, dom in (("18197.45", 4), ("18200", 5)):
        ing.store_file(db, "index_close", DAY, Fetched(
            url, 200, index_csv(close=close), datetime(2023, 1, dom, 10, tzinfo=IST), None))
    query = "SELECT * FROM index_daily ORDER BY ALL"
    before = db.con.execute(query).fetchall()
    ing.rebuild(db, progress=lambda line: None)
    assert len(before) == 4 and db.con.execute(query).fetchall() == before


def test_bad_or_missing_files_are_logged_and_never_replace_good_ones(db):
    assert ing.store_file(db, "index_close", DAY, fetched(b"", 404)) == "missing"
    assert ing.store_file(db, "index_close", DAY, fetched(b"<html>")) == "rejected"
    assert ing.store_file(db, "index_close", DAY, fetched(index_csv())) == "loaded"
    for bad in (fetched(b"", 404), fetched(b"<html>")):
        assert ing.store_file(db, "index_close", DAY, bad) == "unchanged"
    assert db.con.execute("SELECT status FROM ingest_log").fetchall() == [("loaded",)]
    assert db.con.execute("SELECT count(*) FROM index_daily").fetchone() == (2,)


def test_reads_filter_on_keys_only(db):
    view = db.as_of(datetime(2023, 1, 5, tzinfo=IST))
    with pytest.raises(ValueError, match="keys"):
        view.read("index_daily", close=18197.45)


def test_audit_reports_gaps_and_disagreements(db):
    db.con.execute("INSERT INTO trading_days VALUES (?, 18000)", [DAY])
    ing.store_file(db, "index_close", DAY, fetched(index_csv()))
    found = {c.name: len(c.problems) for c in audit(db)}
    assert found["coverage"] == 2 and found["two sources"] == 1


# --- live ------------------------------------------------------------------

def candles(*rows, at):
    return fetched(json.dumps({"data": {"candles": rows}}).encode(), at=at)


def bar(clock, close=101.0):
    return [f"2026-12-23T{clock}:00+05:30", 100.0, 102.0, 99.0, close, 0, 0]


def test_unfinished_and_auction_bars_are_held_back():
    def visible(hour, minute, *clocks):
        at = datetime(2026, 12, 23, hour, minute, 30, tzinfo=IST)
        return len(parse_index_bars("NIFTY 50", candles(*map(bar, clocks), at=at)))

    assert visible(10, 1, "10:00", "10:01") == 1
    assert visible(15, 41, "15:29", "15:39") == 1
    assert visible(15, 46, "15:29", "15:39") == 2


def test_repeated_and_revised_bars(db):
    at = datetime(2026, 12, 23, 11, tzinfo=IST)
    later = datetime(2026, 12, 23, 12, tzinfo=IST)
    first = candles(bar("10:00"), at=at)
    assert store_index_bars(db, "NIFTY 50", first) == 1
    assert store_index_bars(db, "NIFTY 50", first) == 0
    assert store_index_bars(db, "NIFTY 50", candles(bar("10:00", 101.5), at=later)) == 1
    assert db.as_of(at).read("index_bars").close.tolist() == [101]
    assert db.as_of(later).read("index_bars").close.tolist() == [101.5]


def test_market_open_follows_the_data():
    def is_open(hour, minute, *rows):
        return market_is_open(candles(*rows, at=datetime(2026, 12, 23, hour, minute, tzinfo=IST)))

    assert is_open(10, 2, bar("10:00"), bar("10:01"))
    assert not is_open(19, 53, bar("15:39"))
    assert not is_open(10, 2)  # holiday: no bars today


def test_option_chain_layout():
    quote = {"ltp": 148.9, "volume": 10, "oi": 650, "close_price": 1, "bid_price": 148.5,
             "bid_qty": 65, "ask_price": 149, "ask_qty": 130, "prev_oi": 0}
    item = {"expiry": "2026-12-29", "strike_price": 25500, "underlying_spot_price": 25465.2,
            "underlying_key": "NSE_INDEX|Nifty 50",
            "call_options": {"market_data": quote, "option_greeks": {"iv": 12.1, "delta": 0.5}},
            "put_options": {}}
    f = fetched(json.dumps({"data": [item]}).encode())
    df = parse_option_chain(f, date(2026, 12, 29), True)
    assert df[["option_type", "bid", "ask", "iv"]].values.tolist() == [["CE", 148.5, 149, 12.1]]
    with pytest.raises(BadFile):
        parse_option_chain(f, date(2027, 1, 5), True)
