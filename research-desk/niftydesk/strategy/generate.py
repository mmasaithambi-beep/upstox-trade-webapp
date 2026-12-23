"""Propose a limited number of strategies, each tied to a stated idea.

The more strategies are tried, the better the luckiest looks. So the number is small,
each comes from a reason written down beforehand, and every one is stored, including
those found impractical. Screening here never looks at profit.
"""

from __future__ import annotations

import itertools
import json
import random
import statistics
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path

from ..core.clock import HOLDOUT_START, IST
from ..core.config import PAPER
from ..core.experiments import Ledger
from ..core.store import Store
from .build import Proposal, propose
from .market import MarketState, market_states
from .spec import Condition, StrategySpec

MIN_TRADES = 30  # fewer possible trades than this cannot be judged


@dataclass(frozen=True)
class Idea:
    name: str
    reason: str
    templates: tuple[str, ...]
    conditions: tuple[Condition | None, ...]


IDEAS = (
    Idea("volatility premium",
         "Buyers of insurance tend to overpay, so selling both sides may earn a premium",
         ("iron_condor",), (None, Condition("vix_rank", ">=", 0.7))),
    Idea("trend up", "Rising markets tend to keep rising for a while",
         ("bull_put_spread", "bull_call_spread"), (Condition("trend", ">=", 1.0),)),
    Idea("trend down", "Falling markets tend to keep falling for a while",
         ("bear_call_spread", "bear_put_spread"), (Condition("trend", "<=", -1.0),)),
    Idea("panic fades", "After a sudden jump in fear, option prices overshoot and markets settle",
         ("bull_put_spread", "iron_condor"), (Condition("vix_change", ">=", 2.0),)),
    Idea("cheap options", "When VIX is unusually low, large moves may be underpriced",
         ("long_strangle", "bull_call_spread", "bear_put_spread"),
         (Condition("vix_rank", "<=", 0.2),)),
    Idea("funding stress", "An unusually low futures premium shows hedging and bigger moves ahead",
         ("long_strangle", "bear_put_spread"), (Condition("futures_premium", "<=", -2.0),)),
    Idea("crowded longs", "An unusually high futures premium shows crowded buying that may unwind",
         ("bear_call_spread",), (Condition("futures_premium", ">=", 2.0),)),
    Idea("follow FIIs up", "Foreign investors adding index longs may be better informed",
         ("bull_put_spread", "bull_call_spread"), (Condition("fii_net_change", ">=", 2.0),)),
    Idea("follow FIIs down", "Foreign investors cutting index longs may be better informed",
         ("bear_call_spread", "bear_put_spread"), (Condition("fii_net_change", "<=", -2.0),)),
)

_CREDIT = {"bull_put_spread", "bear_call_spread", "iron_condor"}


def _choices(idea: Idea) -> list[StrategySpec]:
    """Every allowed combination for one idea."""
    out = []
    for template, condition in itertools.product(idea.templates, idea.conditions):
        distances = (0.75, 1.0, 1.25) if template in _CREDIT else (0.0, 0.5)
        widths = (None,) if template == "long_strangle" else (100, 150, 200)
        for days, distance, width, target, stop, early in itertools.product(
            (3, 7, 21), distances, widths, (None, 0.5), (None, 0.5), (0, 1)
        ):
            out.append(StrategySpec(template, days, distance, width, target, stop, early, condition))
    return out


def candidates(count: int, seed: int) -> list[tuple[Idea, StrategySpec]]:
    """`count` different strategies, shared evenly between the ideas."""
    rng = random.Random(seed)
    pools = [(idea, rng.sample(c, len(c))) for idea in IDEAS for c in [_choices(idea)]]
    picks: list[tuple[Idea, StrategySpec]] = []
    while len(picks) < count and any(pool for _, pool in pools):
        for idea, pool in pools:
            if pool and len(picks) < count:
                picks.append((idea, pool.pop()))
    return picks


def screen(spec: StrategySpec, states: list[MarketState]) -> dict:
    """Could this have been traded, and at what risk? Uses no later prices.

    Counts trades as if each were held to expiry, one at a time.
    """
    trades: list[Proposal] = []
    reasons: Counter = Counter()
    for state in states:
        if trades and state.day < trades[-1].expiry:
            continue
        result = propose(spec, state)
        if isinstance(result, Proposal):
            trades.append(result)
        else:
            reasons[result] += 1
    limit = PAPER.capital * PAPER.max_risk_per_trade
    affordable = [t for t in trades if -t.worst_case <= limit]
    problem = ""
    if len(trades) < MIN_TRADES:
        problem = f"only {len(trades)} possible trades"
    elif len(affordable) < MIN_TRADES or len(affordable) < len(trades) / 2:
        problem = f"one lot fits the risk limit in only {len(affordable)} of {len(trades)} trades"
    return {
        "trades": len(trades), "affordable": len(affordable),
        "median_premium": round(statistics.median(t.premium for t in trades)) if trades else None,
        "median_worst": round(statistics.median(t.worst_case for t in trades)) if trades else None,
        "not_traded": dict(reasons), "problem": problem,
    }


def generate(store: Store, evidence_dir: Path, count: int = 45, seed: int = 1) -> tuple[list[dict], str]:
    """Generate, screen on pre-holdout data, and store. Returns (rows, experiment id)."""
    store.con.execute("""CREATE TABLE IF NOT EXISTS strategies (
        strategy_id VARCHAR PRIMARY KEY, idea VARCHAR, reason VARCHAR, spec VARCHAR,
        usable BOOLEAN, screening VARCHAR, experiment_id VARCHAR, created_at TIMESTAMPTZ)""")
    view = store.as_of(datetime.combine(HOLDOUT_START, time(), IST))
    shas = {r[0] for table in ("fo_daily", "index_daily", "participant_oi", "crypto_funding")
            for r in store.con.execute(
                f"SELECT DISTINCT source_sha256 FROM {table} WHERE available_at <= ?",
                [view.at]).fetchall()}
    with Ledger(store).run(
        "strategy_generation", "These strategies can be traded within the paper risk limit",
        {"count": count, "min_trades": MIN_TRADES, "data_before": HOLDOUT_START.isoformat(),
         "capital": PAPER.capital, "max_risk_per_trade": PAPER.max_risk_per_trade},
        [store.manifest(shas)], seed,
    ) as run:
        states = market_states(view)
        rows = [{"strategy_id": spec.id, "idea": idea.name, "reason": idea.reason,
                 "spec": json.loads(spec.to_json()), "describe": spec.describe(),
                 **screen(spec, states)} for idea, spec in candidates(count, seed)]
        evidence_dir.mkdir(parents=True, exist_ok=True)
        path = evidence_dir / f"{run.id}.json"
        path.write_text(json.dumps(rows, indent=1))
        for r in rows:
            screening = {k: r[k] for k in ("trades", "affordable", "median_premium",
                                           "median_worst", "not_traded", "problem")}
            store.con.execute(
                "INSERT INTO strategies VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                [r["strategy_id"], r["idea"], r["reason"], json.dumps(r["spec"], sort_keys=True),
                 not r["problem"], json.dumps(screening), run.id, datetime.now(IST)])
        run.finish({"proposed": len(rows), "usable": sum(not r["problem"] for r in rows)}, path)
    return rows, run.id


def stored(store: Store, usable_only: bool = True) -> list[tuple[str, StrategySpec]]:
    """(idea, strategy) for every stored strategy."""
    rows = store.con.execute(
        "SELECT idea, spec FROM strategies WHERE usable OR NOT ? ORDER BY idea, strategy_id",
        [usable_only]).fetchall()
    return [(idea, StrategySpec.from_dict(json.loads(spec))) for idea, spec in rows]
