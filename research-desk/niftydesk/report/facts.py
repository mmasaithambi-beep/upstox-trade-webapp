"""Collect the day's figures from the database into one plain dictionary."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from ..core.clock import IST
from ..core.config import PAPER
from ..core.experiments import Ledger
from ..core.store import Store

CHART_DAYS = 60
GAP_DAYS = 30  # calendar days of live quotes used to measure bid-ask gaps


def _rows(store: Store, sql: str, values: list | None = None) -> list[dict]:
    cursor = store.con.execute(sql, values or [])
    names = [c[0] for c in cursor.description]
    return [dict(zip(names, r)) for r in cursor.fetchall()]


def newest_day(store: Store) -> date | None:
    """Last session for which both the index and the derivatives files are stored."""
    return store.con.execute("SELECT max(trade_date) FROM index_daily WHERE name = 'NIFTY 50' "
                             "AND trade_date IN (SELECT DISTINCT trade_date FROM fo_daily)"
                             ).fetchone()[0]


def _index(store: Store, name: str, day: date) -> list[dict]:
    return _rows(store, """
        SELECT * FROM (SELECT trade_date AS day, close FROM index_daily
            WHERE name = ? AND trade_date <= ?
            QUALIFY row_number() OVER (PARTITION BY trade_date ORDER BY available_at DESC) = 1
            ORDER BY trade_date DESC LIMIT ?) ORDER BY day""", [name, day, CHART_DAYS + 1])


def _gaps(store: Store, day: date, min_points: float, share: float) -> list[dict]:
    """Half the bid-ask gap really quoted near the money, beside what the backtest assumes."""
    return _rows(store, """
        WITH q AS (SELECT (bid + ask) / 2 AS mid, (ask - bid) / 2 AS half, snapshot_at
            FROM option_chain WHERE market_open AND bid > 0 AND ask >= bid AND volume_units > 0
              AND abs(strike / spot - 1) <= 0.03 AND snapshot_at::DATE BETWEEN ? AND ?)
        SELECT CASE WHEN mid < 10 THEN 'under 10' WHEN mid < 50 THEN '10 to 50'
                    WHEN mid < 200 THEN '50 to 200' ELSE '200 and over' END AS premium,
               count(*) AS quotes, count(DISTINCT snapshot_at::DATE) AS days,
               median(half) AS real, median(greatest(?, ? * mid)) AS assumed
        FROM q GROUP BY 1 ORDER BY min(mid)""",
        [day - timedelta(days=GAP_DAYS), day, min_points, share])


def _paper(store: Store, day: date) -> dict:
    events = _rows(store, "SELECT event, payload FROM experiment_events "
                          "WHERE event LIKE 'PAPER_%' ORDER BY seq")
    trades: dict[str, dict] = {}
    decisions = []
    for e in events:
        b = json.loads(e["payload"])
        if e["event"] == "PAPER_OPEN":
            t = b["trade"]
            trades[t["id"]] = {**t, "strategy_id": b["strategy_id"], "net": None}
            if t["opened"][:10] == str(day):
                decisions.append((b["strategy_id"], "opened a trade"))
        elif e["event"] == "PAPER_CLOSE":
            trades[b["id"]].update(net=b["net"], closed=b["day"], why=b["why"])
            if b["day"] == str(day):
                decisions.append((b["strategy_id"], f"closed a trade ({b['why']})"))
        elif e["event"] == "PAPER_SKIP" and b["day"] == str(day):
            decisions.append((b["strategy_id"], b["reason"]))
    closed = [t for t in trades.values() if t["net"] is not None]
    return {"open": [t for t in trades.values() if t["net"] is None], "closed": closed,
            "net": sum(t["net"] for t in closed), "decisions": decisions}


def _risk(store: Store) -> dict:
    last = _rows(store, "SELECT kind, note FROM risk_events WHERE kind IN ('halt', 'resume') "
                        "ORDER BY seq DESC LIMIT 1")
    equity = _rows(store, "SELECT equity, recorded_at FROM risk_events WHERE kind = 'equity' "
                          "ORDER BY seq DESC LIMIT 1")
    return {"halted": last[0]["note"] if last and last[0]["kind"] == "halt" else None,
            "equity": equity[0]["equity"] if equity else PAPER.capital,
            "limits": [("Risk per trade", PAPER.max_risk_per_trade),
                       ("All open trades together", PAPER.max_open_risk),
                       ("Loss in a day", PAPER.max_daily_loss),
                       ("Fall from the peak", PAPER.max_drawdown)]}


def _strategies(store: Store) -> dict:
    latest = _rows(store, """
        SELECT v.strategy_id, v.stage, v.passed, v.reasons, s.idea,
               json_extract_string(s.spec, '$.template') AS template
        FROM (SELECT * FROM verdicts QUALIFY row_number() OVER
              (PARTITION BY strategy_id, stage ORDER BY judged_at DESC) = 1) v
        LEFT JOIN strategies s USING (strategy_id) ORDER BY s.idea, v.strategy_id""")
    first = [r for r in latest if r["stage"] == "before holdout"]
    return {"tried": len(first), "passed_first": sum(r["passed"] for r in first),
            "proven": [r["strategy_id"] for r in latest if r["stage"] == "holdout" and r["passed"]],
            "rows": [{**r, "reasons": json.loads(r["reasons"])} for r in first]}


def gather(store: Store, day: date, written: datetime, expected: date | None, news: dict,
           headlines: list[dict], measures: dict[str, str], slippage: tuple[float, float]) -> dict:
    """`expected` is the last session per the exchange calendar, or None if it was unreadable.
    `news`, `headlines`, `measures` and `slippage` belong to layers this one may not import."""
    tables = {r["table_name"] for r in _rows(store, "SELECT table_name FROM information_schema.tables")}
    nifty, vix = _index(store, "NIFTY 50", day), _index(store, "INDIA VIX", day)
    quotes = _rows(store, "SELECT count(DISTINCT snapshot_at) AS n FROM option_chain "
                          "WHERE market_open AND snapshot_at::DATE = ?", [day])[0]["n"]
    paper = _paper(store, day)
    risk = _risk(store) if "risk_events" in tables else None
    ledger = Ledger(store)
    unusual = [{**r, "meaning": measures.get(r["feature"], r["feature"])} for r in _rows(
        store, "SELECT feature, value, usual, score, flagged FROM anomaly_scores "
               "WHERE trade_date = ? ORDER BY abs(score) DESC", [day])]

    attention = []
    if expected is None:
        attention.append("The exchange calendar could not be read, so a missing day would not show.")
    elif day < expected:
        attention.append(f"NSE's files for {expected:%d %b} are missing. This report covers {day:%d %b}.")
    if not quotes:
        attention.append("No live quotes were saved during this session, so nothing could be paper traded.")
    elif not paper["decisions"]:
        attention.append("Quotes were saved, but paper trading recorded no decision.")
    if any("are missing" in reason for _, reason in paper["decisions"]):
        attention.append("Paper trading skipped the day because end-of-day files were missing.")
    if risk and risk["halted"]:
        attention.append(f"New paper trades are stopped: {risk['halted']}")
    if not unusual:
        attention.append("Unusual activity could not be scored for this session.")
    if problems := ledger.verify():
        attention.append(f"The experiment record has {len(problems)} problem(s): {problems[0]}")

    return {
        "day": day, "written": written.astimezone(IST), "attention": attention,
        "nifty": nifty, "vix": vix, "unusual": unusual, "news": news, "headlines": headlines,
        "quotes": quotes, "gaps": _gaps(store, day, *slippage), "paper": paper, "risk": risk,
        "strategies": _strategies(store) if {"verdicts", "strategies"} <= tables else None,
        "fingerprint": ledger.head()[:16],
        "files": _rows(store, """
            SELECT DISTINCT url, sha256 FROM source_files WHERE sha256 IN (
                SELECT source_sha256 FROM index_daily WHERE trade_date = ? UNION
                SELECT source_sha256 FROM fo_daily WHERE trade_date = ? UNION
                SELECT source_sha256 FROM participant_oi WHERE trade_date = ?) ORDER BY url""",
            [day, day, day]),
    }


def change(series: list[dict]) -> float | None:
    """Percent change of the last close on the one before."""
    return 100 * (series[-1]["close"] / series[-2]["close"] - 1) if len(series) > 1 else None


def short_text(f: dict) -> str:
    """The Telegram version."""
    def level(name: str, series: list[dict], digits: int) -> str:
        move = change(series)
        return (f"{name} {series[-1]['close']:,.{digits}f}"
                + (f" ({move:+.1f}%)" if move is not None else "")) if series else f"{name} unknown"

    flagged = [u["meaning"].split(",")[0] for u in f["unusual"] if u["flagged"]]
    tone = f["news"].get("driver_tone")
    return "\n".join([
        f"REPORT for {f['day']:%d %b %Y}" + (f": {len(f['attention'])} thing(s) need attention"
                                             if f["attention"] else ""),
        f"{level('NIFTY', f['nifty'], 2)}, {level('VIX', f['vix'], 2)}. "
        f"Unusual: {'; '.join(flagged) or 'nothing'}. "
        f"News tone {f'{tone:+.2f}' if tone is not None else 'unknown'}.",
        f"Proven strategies: {len(f['strategies']['proven']) if f['strategies'] else 0}. "
        "Full report on your computer: python -m niftydesk report --open"])
