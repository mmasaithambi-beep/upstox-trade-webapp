"""Checks across the stored history. Reads only; changes nothing."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from ..core.store import Store

_LATEST = """(SELECT * FROM fo_daily QUALIFY row_number() OVER (
    PARTITION BY trade_date, kind, expiry, strike, option_type ORDER BY available_at DESC) = 1)"""


@dataclass
class Check:
    name: str
    question: str
    problems: pd.DataFrame


_CHECKS = {
    "coverage": ("Is every file present for every trading day?", """
        SELECT d.day, s.dataset, coalesce(l.status, 'not attempted') AS status, l.detail
        FROM trading_days d
        CROSS JOIN (SELECT unnest(['fo_bhavcopy', 'index_close', 'participant_oi']) AS dataset) s
        LEFT JOIN ingest_log l ON l.trade_date = d.day AND l.dataset = s.dataset
        WHERE l.status IS DISTINCT FROM 'loaded' ORDER BY ALL"""),
    "two sources": ("Do NSE and Upstox agree on the NIFTY close (within 0.05)?", """
        SELECT trade_date, i.close AS nse, d.nifty_close AS upstox
        FROM index_daily i JOIN trading_days d ON d.day = i.trade_date
        WHERE name = 'NIFTY 50' AND abs(i.close - d.nifty_close) > 0.05 ORDER BY 1"""),
    "futures vs spot": ("Is the near future within 3% of the index?", """
        SELECT f.trade_date, f.expiry, f.close AS future, i.close AS spot
        FROM (SELECT * FROM fo_daily WHERE kind = 'FUT'
              QUALIFY row_number() OVER (PARTITION BY trade_date ORDER BY expiry) = 1) f
        JOIN index_daily i ON i.trade_date = f.trade_date AND i.name = 'NIFTY 50'
        WHERE abs(f.close / i.close - 1) > 0.03 ORDER BY 1"""),
    "open interest": ("Does OI roll forward day to day (gaps under 0.5% of the total)?", f"""
        WITH ordered AS (
            SELECT *, lag(oi_units) OVER w AS prev_oi, lag(trade_date) OVER w AS prev_date
            FROM {_LATEST} WINDOW w AS (PARTITION BY kind, expiry, strike, option_type
                                        ORDER BY trade_date)),
        days AS (SELECT day, lag(day) OVER (ORDER BY day) AS prev_day FROM trading_days)
        SELECT trade_date, count(*) FILTER (oi_units - prev_oi <> oi_change_units) AS contracts,
               round(100 * sum(abs(oi_units - prev_oi - oi_change_units)) / sum(prev_oi), 3)
                   AS gap_pct
        FROM ordered JOIN days ON day = trade_date AND prev_day = prev_date
        GROUP BY 1 HAVING gap_pct > 0.5 ORDER BY 1"""),
    "lot size": ("Is each expiry's lot size a known NIFTY lot (25, 50, 65 or 75)?", """
        SELECT trade_date, expiry, lot_size, count(*) AS contracts FROM fo_daily
        WHERE lot_size NOT IN (25, 50, 65, 75) GROUP BY ALL ORDER BY ALL"""),
    "lot size known": ("Is the lot size known for every traded contract?", """
        SELECT year(trade_date) AS year, count(*) AS contracts, sum(contracts) AS volume
        FROM fo_daily WHERE contracts > 0 AND lot_size IS NULL GROUP BY 1 ORDER BY 1"""),
}


def audit(store: Store) -> list[Check]:
    return [Check(name, question, store.con.execute(sql).df())
            for name, (question, sql) in _CHECKS.items()]


def summary(store: Store) -> pd.DataFrame:
    """What is stored, per year."""
    return store.con.execute(f"""
        SELECT year(trade_date) AS year, count(DISTINCT trade_date) AS days,
               count(*) FILTER (kind = 'OPT') AS option_rows,
               round(100.0 * count(*) FILTER (kind = 'OPT' AND contracts = 0)
                     / count(*) FILTER (kind = 'OPT'), 1) AS untraded_pct,
               string_agg(DISTINCT lot_size::VARCHAR, '/' ORDER BY lot_size::VARCHAR) AS lot_sizes
        FROM {_LATEST} GROUP BY 1 ORDER BY 1""").df()
