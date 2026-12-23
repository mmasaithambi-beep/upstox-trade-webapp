"""Verdicts. The pass marks below were fixed before any verdict was seen.

Stage 1 uses only data before the holdout. Stage 2 opens the holdout for a strategy that
passed stage 1, once ever: the attempt is in the ledger before the data is read, so even a
crash uses it up.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from pathlib import Path

import numpy as np

from ..core.clock import HOLDOUT_START, IST
from ..core.experiments import Ledger
from ..core.store import Store
from .audit import Auditor, monthly_points
from .luck import luck_test

MIN_TRADES = 30
MAX_LUCK = 0.05
HARSH_SLIPPAGE = 2.0
HOLDOUT_MIN_TRADES = 10
HOLDOUT_LUCK = 0.10  # shared by all attempts ever: half for the first, a quarter for the next...
FIRST_DAY = date(2019, 1, 1)


def _create(store: Store) -> None:
    store.con.execute("""CREATE TABLE IF NOT EXISTS verdicts (
        strategy_id VARCHAR, stage VARCHAR, passed BOOLEAN, reasons VARCHAR,
        experiment_id VARCHAR, judged_at TIMESTAMPTZ)""")


def _save(store: Store, stage: str, rows: list[dict], experiment: str) -> None:
    for r in rows:
        store.con.execute("INSERT INTO verdicts VALUES (?, ?, ?, ?, ?, ?)", [
            r["strategy_id"], stage, not r["reasons"], json.dumps(r["reasons"]), experiment,
            datetime.now(IST)])


def _backtests(store: Store) -> tuple[dict[str, dict], list[str]]:
    """Newest finished backtest of every strategy ever tried, and the sources used."""
    if problems := Ledger(store).verify():
        raise ValueError(f"the experiment record is not intact: {problems}")
    started = store.con.execute("""
        SELECT experiment_id, payload FROM experiment_events
        WHERE event = 'STARTED' AND json_extract_string(payload, '$.family') = 'backtest'
        ORDER BY seq""").fetchall()
    finished = dict(store.con.execute(
        "SELECT experiment_id, payload FROM experiment_events WHERE event = 'FINISHED'").fetchall())
    tried, latest, sources = set(), {}, set()
    for experiment, payload in started:
        p = json.loads(payload)
        strategy = p["params"]["strategy_id"]
        tried.add(strategy)
        if experiment in finished:
            f = json.loads(finished[experiment])
            content = Path(f["evidence"]).read_bytes()
            if hashlib.sha256(content).hexdigest() != f["evidence_sha256"]:
                raise ValueError(f"evidence for {experiment} changed")
            latest[strategy] = {"hypothesis": p["hypothesis"], "backtest": experiment,
                                "trades": json.loads(content)}
            sources |= set(p["sources"])
    if missing := tried - latest.keys():
        raise ValueError(f"tried but never finished, so luck cannot be judged: {sorted(missing)}")
    return latest, sorted(sources)


def judge(store: Store, evidence_dir: Path) -> list[dict]:
    """Stage 1, for every strategy ever backtested."""
    _create(store)
    strategies, sources = _backtests(store)
    if not strategies:
        return []
    with Ledger(store).run(
        "validation", "Some strategies have an edge that luck does not explain",
        {"strategies_tried": len(strategies), "min_trades": MIN_TRADES, "max_luck": MAX_LUCK,
         "harsh_slippage": HARSH_SLIPPAGE, "data_before": HOLDOUT_START.isoformat()}, sources,
    ) as run:
        view = store.as_of(datetime.combine(HOLDOUT_START, time(), IST))
        auditor = Auditor(view, [t for s in strategies.values() for t in s["trades"]])
        rows, columns = [], []
        for strategy, s in sorted(strategies.items()):
            trades = s["trades"]
            problems = auditor.problems(trades, FIRST_DAY, HOLDOUT_START)
            reasons = [f"trade log: {len(problems)} problems"] if problems else []
            nets = [] if problems else [auditor.net(t) for t in trades]
            harsh = 0 if problems else sum(auditor.net(t, HARSH_SLIPPAGE) for t in trades)
            years: dict[str, float] = {}
            for t, x in zip(trades, nets):
                years[t["exited"][:4]] = years.get(t["exited"][:4], 0) + x
            without_best = sum(nets) - max(years.values(), default=0)
            if len(trades) < MIN_TRADES:
                reasons.append(f"only {len(trades)} trades")
            if not problems:
                reasons += [text for bad, text in (
                    (sum(nets) <= 0, "loses money"),
                    (sum(nets) > 0 >= harsh, "loses money if the bid-ask gap doubles"),
                    (sum(nets) > 0 >= without_best, "loses money without its best year"),
                ) if bad]
            columns.append(monthly_points(trades, nets, FIRST_DAY, HOLDOUT_START - timedelta(1)))
            rows.append({
                "strategy_id": strategy, "hypothesis": s["hypothesis"], "trades": len(trades),
                "net": round(sum(nets)), "net_double_slippage": round(harsh),
                "net_without_best_year": round(without_best), "problems": problems[:20],
                "reasons": reasons})
        # Every strategy counts as an attempt, including those already refused.
        scores, luck = luck_test(np.array(columns).T)
        for r, t, p in zip(rows, scores, luck):
            r.update(t=round(float(t), 2), luck=round(float(p), 4))
            if p > MAX_LUCK:
                r["reasons"].append("luck could explain it")
        evidence_dir.mkdir(parents=True, exist_ok=True)
        path = evidence_dir / f"{run.id}.json"
        path.write_text(json.dumps(rows, indent=1))
        run.finish({"judged": len(rows), "passed": sum(not r["reasons"] for r in rows),
                    "trades_audited": sum(r["trades"] for r in rows)}, path)
        _save(store, "before holdout", rows, run.id)
    return rows


def open_holdout(store: Store, strategy: str, replay: Callable[[], list[dict]],
                 evidence_dir: Path) -> dict:
    """Stage 2. `replay` runs the strategy on the holdout; it is called only if allowed."""
    _create(store)
    latest = store.con.execute(
        "SELECT passed FROM verdicts WHERE strategy_id = ? AND stage = 'before holdout' "
        "ORDER BY judged_at DESC LIMIT 1", [strategy]).fetchone()
    if not latest or not latest[0]:
        raise PermissionError(f"{strategy} has not passed on the earlier data")
    opened = [r[0] for r in store.con.execute(
        "SELECT json_extract_string(payload, '$.params.strategy_id') FROM experiment_events "
        "WHERE event = 'STARTED' AND json_extract_string(payload, '$.family') = 'holdout'"
    ).fetchall()]
    if strategy in opened:
        raise PermissionError(f"{strategy} has already used its one attempt")
    max_luck = HOLDOUT_LUCK / 2 ** (len(opened) + 1)
    _, sources = _backtests(store)
    with Ledger(store).run(
        "holdout", "The edge is still there in data nobody has looked at",
        {"strategy_id": strategy, "attempt": len(opened) + 1, "max_luck": max_luck,
         "min_trades": HOLDOUT_MIN_TRADES, "data_from": HOLDOUT_START.isoformat()}, sources,
    ) as run:
        now = datetime.now(IST)
        trades = replay()
        auditor = Auditor(store.as_of(now), trades)
        problems = auditor.problems(trades, HOLDOUT_START, now.date() + timedelta(1))
        nets = [] if problems else [auditor.net(t) for t in trades]
        harsh = 0 if problems else sum(auditor.net(t, HARSH_SLIPPAGE) for t in trades)
        months = monthly_points(trades, nets, HOLDOUT_START, auditor.sessions[-1])
        t, luck = (float(x[0]) for x in luck_test(np.array([months]).T))
        reasons = [text for bad, text in (
            (bool(problems), f"trade log: {len(problems)} problems"),
            (len(trades) < HOLDOUT_MIN_TRADES, f"only {len(trades)} trades"),
            (harsh <= 0, "loses money if the bid-ask gap doubles"),
            (luck > max_luck, "luck could explain it")) if bad]
        row = {"strategy_id": strategy, "trades": len(trades), "net": round(sum(nets)),
               "net_double_slippage": round(harsh), "t": round(t, 2), "luck": round(luck, 4),
               "max_luck": max_luck, "problems": problems[:20], "reasons": reasons}
        evidence_dir.mkdir(parents=True, exist_ok=True)
        path = evidence_dir / f"{run.id}.json"
        path.write_text(json.dumps({"verdict": row, "trades": trades}, indent=1))
        run.finish({k: row[k] for k in ("trades", "net", "t", "luck")} | {"passed": not reasons}, path)
        _save(store, "holdout", [row], run.id)
    return row


def approved(store: Store) -> list[str]:
    """Strategies that passed both stages."""
    _create(store)
    return [r[0] for r in store.con.execute(
        "SELECT DISTINCT strategy_id FROM verdicts WHERE stage = 'holdout' AND passed ORDER BY 1"
    ).fetchall()]
