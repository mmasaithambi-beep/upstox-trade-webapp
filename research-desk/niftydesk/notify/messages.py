"""What to say. Built only from what is already in the record; nothing is recalculated."""

from __future__ import annotations

import json
from datetime import date, datetime

from ..core.clock import IST
from ..core.experiments import Ledger
from ..core.store import Store

NOT_REAL = "Pretend money. No order was sent. Do not copy this trade."


def _rows(store: Store, sql: str, values: list | None = None) -> list[tuple]:
    return store.con.execute(sql, values or []).fetchall()


def _tables(store: Store) -> set[str]:
    return {r[0] for r in _rows(store, "SELECT table_name FROM information_schema.tables")}


def event_message(event: str, b: dict) -> str | None:
    """The message for one paper trading event, or None if it needs no message."""
    if event == "PAPER_OPEN":
        t = b["trade"]
        legs = "\n".join(f"{'BUY' if side > 0 else 'SELL'} {t['quantity']} x {strike:g} {kind} @ {price:g}"
                         for side, kind, strike, price in t["legs"])
        return (f"PAPER TRADE OPENED [{t['label'].upper()} strategy]\n{b['strategy_id']}, "
                f"expiry {t['expiry']}\n{legs}\nShould not lose more than Rs {t['risk']:,.0f}\n{NOT_REAL}")
    if event == "PAPER_CLOSE":
        return (f"PAPER TRADE CLOSED ({b['why']})\n{b['id']}\n"
                f"Result after costs: Rs {b['net']:+,.0f}\nPretend money.")
    return None


def halt_message(why: str) -> str:
    return (f"RISK DESK: new paper trades are STOPPED\n{why}\n"
            "Nothing new opens until you review and run:\n"
            'python -m niftydesk risk --resume "what you reviewed"')


def daily_message(store: Store, now: datetime, trading_day: bool | None, failure: str = "") -> str:
    """The once-a-day check. `trading_day` is None if the calendar could not be read."""
    today, tables = now.astimezone(IST).date(), _tables(store)
    warnings = [failure] if failure else []

    def one(table: str, sql: str, values: list | None = None):
        return _rows(store, sql, values)[0][0] if table in tables else None

    snapshots = one("option_chain", "SELECT count(DISTINCT snapshot_at) FROM option_chain "
                    "WHERE market_open AND snapshot_at::DATE = ?", [today]) or 0
    newest: date | None = one("fo_daily", "SELECT max(trade_date) FROM fo_daily")
    news = one("news_items", "SELECT count(*) FROM news_items WHERE available_at::DATE = ?", [today]) or 0
    if trading_day is None:
        warnings.append("The exchange calendar could not be read")
    elif trading_day and not snapshots:
        warnings.append("No live quotes were saved today")
    if trading_day and newest != today:
        warnings.append(f"NSE's files for today are not in; newest is {newest or 'none'}")
    if problems := Ledger(store).verify():
        warnings.append(f"The experiment record has {len(problems)} problem(s): {problems[0]}")

    events = [(e, json.loads(b)) for e, b in _rows(
        store, "SELECT event, payload FROM experiment_events WHERE event LIKE 'PAPER_%' ORDER BY seq")]
    closed = [b for e, b in events if e == "PAPER_CLOSE"]
    opened = sum(e == "PAPER_OPEN" for e, _ in events)
    lines = [f"DAILY CHECK {today:%d %b %Y}: " + ("NEEDS ATTENTION" if warnings else "all well")]
    lines += [f"! {w}" for w in warnings]
    lines.append({True: f"Live quote sets saved: {snapshots}", False: "Market closed today",
                  None: f"Live quote sets saved: {snapshots}"}[trading_day])
    lines.append(f"Newest NSE day: {newest or 'none'}. Headlines today: {news}")
    lines.append(f"Paper trades: {opened - len(closed)} open, {len(closed)} closed, "
                 f"net Rs {sum(b['net'] for b in closed):+,.0f} (pretend money)")
    lines += [f"{b['strategy_id']}: {b['reason']}" for e, b in events
              if e == "PAPER_SKIP" and b["day"] == str(today)]
    if "risk_events" in tables:
        last = _rows(store, "SELECT kind, note FROM risk_events WHERE kind IN ('halt', 'resume') "
                            "ORDER BY seq DESC LIMIT 1")
        if last and last[0][0] == "halt":
            lines.append(f"New trades are STOPPED: {last[0][1]}")
    # Kept on the phone, this shows later whether the record was cut short or rebuilt.
    lines.append(f"Record fingerprint: {Ledger(store).head()[:16]}")
    return "\n".join(lines)
