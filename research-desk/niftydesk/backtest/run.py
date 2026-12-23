"""Backtest stored strategies on pre-holdout data and record each as an experiment."""

from __future__ import annotations

import json
import math
import statistics
from dataclasses import asdict
from datetime import date, datetime, time
from pathlib import Path

from ..core.clock import HOLDOUT_START, IST
from ..core.config import PAPER
from ..core.experiments import Ledger
from ..core.store import AsOfView, Store
from ..costs import slippage as slip
from ..strategy.generate import stored
from ..strategy.market import market_states, traded_prices
from .engine import Trade, simulate

FAMILY = "backtest"
MIN_TRADES = 30


def settlement_levels(view: AsOfView) -> dict[date, float]:
    """The index level options settle against, for every session.

    On expiry day NSE's settlement column holds this level, but not in 2019 and on some
    days in 2020. The NIFTY close is used wherever the two are more than 2% apart.
    """
    index = view.read("index_daily", name="NIFTY 50", columns=["trade_date", "close"])
    levels = {r.trade_date.date(): float(r.close) for r in index.itertuples()}
    options = view.read("fo_daily", kind="OPT", columns=["trade_date", "expiry", "settle"])
    final = options[options["trade_date"] == options["expiry"]].groupby("trade_date")["settle"].median()
    for day, settle in final.items():
        close = levels.get(day.date())
        if close and abs(settle / close - 1) <= 0.02:
            levels[day.date()] = float(settle)
    return levels


def summarise(trades: list[Trade]) -> dict:
    """Totals are rupees for one lot per trade. Nothing here is a forecast."""
    if not trades:
        return {"trades": 0}
    net = [t.net for t in trades]
    peak = total = drawdown = 0.0
    for x in net:
        total += x
        peak = max(peak, total)
        drawdown = max(drawdown, peak - total)
    years: dict[int, float] = {}
    for t in trades:
        years[t.exited.year] = years.get(t.exited.year, 0) + t.net
    points = [t.net / t.quantity for t in trades]  # comparable across lot sizes
    spread = statistics.stdev(points) if len(points) > 1 else 0
    return {
        "trades": len(trades), "wins": sum(x > 0 for x in net),
        "gross": round(sum(t.gross for t in trades)),
        "slippage": round(sum(t.slippage for t in trades)),
        "charges": round(sum(t.charges for t in trades)), "net": round(sum(net)),
        "drawdown": round(drawdown), "worst_trade": round(min(net)),
        "years": {str(y): round(v) for y, v in sorted(years.items())},
        "points_per_trade": round(statistics.mean(points), 2),
        "t": round(statistics.mean(points) / spread * math.sqrt(len(points)), 2) if spread else None,
    }


def backtest(store: Store, evidence_dir: Path) -> list[dict]:
    view = store.as_of(datetime.combine(HOLDOUT_START, time(), IST))
    shas = {r[0] for table in ("fo_daily", "index_daily", "participant_oi", "crypto_funding")
            for r in store.con.execute(
                f"SELECT DISTINCT source_sha256 FROM {table} WHERE available_at <= ?",
                [view.at]).fetchall()}
    strategies = stored(store)
    if not strategies:
        return []
    sources = [store.manifest(shas)]
    states, prices, levels = market_states(view), traded_prices(view), settlement_levels(view)
    limit = PAPER.capital * PAPER.max_risk_per_trade
    evidence_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for idea, spec in strategies:
        with Ledger(store).run(
            FAMILY, f"{idea}: earns money after costs",
            {"strategy_id": spec.id, "spec": json.loads(spec.to_json()), "max_risk": limit,
             "data_before": HOLDOUT_START.isoformat(), "fill": "next session close",
             "slippage": {"min_points": slip.MIN_POINTS, "share": slip.SHARE}}, sources,
        ) as run:
            trades, skipped = simulate(spec, states, prices, levels, limit)
            harsher, _ = simulate(spec, states, prices, levels, limit, slippage=2.0)
            metrics = {**summarise(trades), "not_traded": dict(skipped),
                       "net_double_slippage": round(sum(t.net for t in harsher))}
            path = evidence_dir / f"{run.id}.json"
            path.write_text(json.dumps([asdict(t) for t in trades], default=str, indent=1))
            run.finish(metrics, path)
        rows.append({"strategy_id": spec.id, "idea": idea, "describe": spec.describe(),
                     "experiment_id": run.id, **metrics})
    return rows


def last_trades(store: Store, strategy_id: str) -> list[dict] | None:
    """The trade log of the newest finished backtest of one strategy."""
    row = store.con.execute("""
        SELECT json_extract_string(f.payload, '$.evidence')
        FROM experiment_events s JOIN experiment_events f USING (experiment_id)
        WHERE s.event = 'STARTED' AND f.event = 'FINISHED'
          AND json_extract_string(s.payload, '$.family') = ?
          AND json_extract_string(s.payload, '$.params.strategy_id') = ?
        ORDER BY f.seq DESC LIMIT 1""", [FAMILY, strategy_id]).fetchone()
    return json.loads(Path(row[0]).read_text()) if row else None


def replay_holdout(store: Store, strategy_id: str) -> list[dict]:
    """Trades decided from 2025 on. Only validation.judge.open_holdout may call this: it
    checks permission and records the attempt first."""
    spec = next(s for _, s in stored(store, usable_only=False) if s.id == strategy_id)
    view = store.as_of(datetime.now(IST))
    states = market_states(view, since=HOLDOUT_START)
    trades, _ = simulate(spec, states, traded_prices(view), settlement_levels(view),
                         PAPER.capital * PAPER.max_risk_per_trade)
    return json.loads(json.dumps([asdict(t) for t in trades], default=str))
