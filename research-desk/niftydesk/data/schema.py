"""Market data tables. All prices are in rupees or index points."""

from __future__ import annotations

from ..core.store import Store

# Table -> (columns, keys identifying one logical row).
TABLES: dict[str, tuple[str, list[str]]] = {
    # NIFTY futures and options, one row per contract per day.
    # `contracts` is traded volume in contracts; open interest is in UNITS.
    "fo_daily": ("""
        trade_date DATE, kind VARCHAR, expiry DATE, strike DOUBLE, option_type VARCHAR,
        open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, settle DOUBLE,
        contracts BIGINT, value_inr DOUBLE, oi_units BIGINT, oi_change_units BIGINT,
        lot_size INTEGER, lot_derived BOOLEAN""",
        ["trade_date", "kind", "expiry", "strike", "option_type"]),
    "index_daily": ("""
        trade_date DATE, name VARCHAR, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
        pe DOUBLE, pb DOUBLE, dividend_yield DOUBLE""",
        ["trade_date", "name"]),
    # Open interest in contracts, by participant type.
    "participant_oi": ("""
        trade_date DATE, participant VARCHAR,
        fut_index_long BIGINT, fut_index_short BIGINT, fut_stock_long BIGINT,
        fut_stock_short BIGINT, call_index_long BIGINT, put_index_long BIGINT,
        call_index_short BIGINT, put_index_short BIGINT, call_stock_long BIGINT,
        put_stock_long BIGINT, call_stock_short BIGINT, put_stock_short BIGINT,
        total_long BIGINT, total_short BIGINT""",
        ["trade_date", "participant"]),
    # Headlines. available_at is when WE first saw one; stated_time is the feed's claim.
    "news_items": ("""
        item_id VARCHAR, title VARCHAR, source VARCHAR, stated_time TIMESTAMPTZ""",
        ["item_id"]),
    # Crypto perpetual funding: a global risk-appetite input, not NIFTY data.
    "crypto_funding": ("""
        symbol VARCHAR, funding_time TIMESTAMPTZ, rate DOUBLE""",
        ["symbol", "funding_time"]),
    "index_bars": ("""
        name VARCHAR, bar_start TIMESTAMPTZ, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE""",
        ["name", "bar_start"]),
    # `market_open` is false for leftover quotes seen outside trading hours: never fill on them.
    "option_chain": ("""
        snapshot_at TIMESTAMPTZ, market_open BOOLEAN, expiry DATE, strike DOUBLE, option_type VARCHAR, spot DOUBLE,
        ltp DOUBLE, bid DOUBLE, bid_qty BIGINT, ask DOUBLE, ask_qty BIGINT,
        volume_units BIGINT, oi_units BIGINT, iv DOUBLE, delta DOUBLE, gamma DOUBLE,
        theta DOUBLE, vega DOUBLE""",
        ["snapshot_at", "expiry", "strike", "option_type"]),
}


# Scores computed by the anomaly package; rebuilt from the tables above at any time.
_ANOMALY_SCORES = """CREATE TABLE IF NOT EXISTS anomaly_scores (
    trade_date DATE, feature VARCHAR, value DOUBLE, usual DOUBLE, score DOUBLE,
    flagged BOOLEAN, available_at TIMESTAMPTZ NOT NULL)"""


def create_tables(store: Store) -> None:
    for name, (columns, keys) in TABLES.items():
        store.con.execute(
            f"CREATE TABLE IF NOT EXISTS {name} "
            f"({columns}, available_at TIMESTAMPTZ NOT NULL, source_sha256 VARCHAR NOT NULL)"
        )
        store.register_pit_table(name, keys)
    store.con.execute(_ANOMALY_SCORES)
    store.register_pit_table("anomaly_scores", ["trade_date", "feature"])
    store.con.execute("""
        CREATE TABLE IF NOT EXISTS trading_days (day DATE PRIMARY KEY, nifty_close DOUBLE);
        CREATE TABLE IF NOT EXISTS ingest_log (
            dataset VARCHAR, trade_date DATE, status VARCHAR, detail VARCHAR,
            sha256 VARCHAR, PRIMARY KEY (dataset, trade_date));
    """)
