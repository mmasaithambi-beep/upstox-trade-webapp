"""Who may import whom. tests/test_architecture.py enforces this table.

The important rows are `risk` and `validation`: neither may import strategy or
backtest code, so a strategy can never influence the checks that judge it.
"""

ALLOWED_IMPORTS: dict[str, set[str]] = {
    "core": set(),
    "costs": {"core"},
    "risk": {"core"},
    "notify": {"core"},
    "data": {"core"},
    "anomaly": {"core", "data"},
    "news": {"core", "data"},
    "strategy": {"core", "data", "anomaly", "news"},
    "backtest": {"core", "data", "strategy", "costs", "risk"},
    "validation": {"core", "data", "costs"},
    "paper": {"core", "data", "strategy", "costs", "risk"},
    "report": {"core", "data"},  # reads stored results, never recomputes them
}

# Top-level modules that wire packages together.
ORCHESTRATORS = {"cli", "layers", "__init__", "__main__"}
