"""Static rules that apply to every component, including ones not written yet."""

import ast
from pathlib import Path

import pytest

import niftydesk
from niftydesk.layers import ALLOWED_IMPORTS, ORCHESTRATORS

PKG = Path(niftydesk.__file__).parent
FILES = sorted(PKG.rglob("*.py"))

# Only these files may use these modules.
RESTRICTED = {
    "requests": {"core/http.py"}, "subprocess": {"core/experiments.py"},
    "ccxt": {"anomaly/crypto_context.py"},
    **{m: set() for m in (
        "urllib3", "urllib.request", "http.client", "httpx", "aiohttp", "socket", "websocket",
        "websockets", "upstox_client", "importlib",
    )},
}
ORDER_CALLS = {
    "place_order", "modify_order", "cancel_order", "place_multi_order", "exit_positions",
    "place_gtt_order", "create_order", "createOrder", "edit_order", "withdraw", "transfer",
    "fetch_balance", "fetchBalance",
}


SENDING = {"post", "put", "patch"}  # HTTP methods that send data


def imports(tree, rel):
    """Absolute dotted names of everything a file imports."""
    package = ["niftydesk", *rel.parts[:-1]]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            stem = ".".join([*base, *([node.module] if node.module else [])])
            yield from (f"{stem}.{a.name}" for a in node.names)


def violations(source, rel):
    tree, found = ast.parse(source), []
    layer = rel.parts[0] if len(rel.parts) > 1 else rel.stem
    if layer not in ALLOWED_IMPORTS and layer not in ORCHESTRATORS:
        found.append(f"{layer} is missing from layers.py")
    for name in imports(tree, rel):
        for module, users in RESTRICTED.items():
            if f"{name}.".startswith(f"{module}.") and rel.as_posix() not in users:
                found.append(f"imports {module}")
        parts = name.split(".")
        if parts[0] == "niftydesk" and layer in ALLOWED_IMPORTS and parts[1:]:
            if parts[1] != layer and parts[1] not in ALLOWED_IMPORTS[layer]:
                found.append(f"{layer} imports {parts[1]}")
        if name.endswith("TelegramSender") and rel.as_posix() != "cli.py":
            found.append("uses TelegramSender")
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in SENDING and rel.as_posix() != "core/http.py":
            found.append(f"sends with .{node.attr}")
        name = getattr(node, "attr", None) or getattr(node, "id", None)
        if name in ORDER_CALLS or name == "__import__":
            found.append(f"uses {name}")
    return found


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.relative_to(PKG).as_posix())
def test_file_obeys_the_rules(path):
    assert violations(path.read_text(), path.relative_to(PKG)) == []


@pytest.mark.parametrize("rel, source", [
    ("risk/limits.py", "from niftydesk.strategy import x"),
    ("risk/limits.py", "from ..strategy.rules import x"),
    ("risk/limits.py", "from .. import strategy"),
    ("validation/checks.py", "import niftydesk.backtest.engine"),
    ("strategy/a.py", "import requests"),
    ("strategy/a.py", "from urllib import request"),
    ("paper/broker.py", "client.place_order()"),
    ("paper/a.py", "session.post(url)"),
    ("paper/a.py", "from ..core.http import TelegramSender"),
    ("mystery/a.py", ""),
])
def test_the_checker_catches_violations(rel, source):
    assert violations(source, Path(rel))


def test_risk_and_validation_are_independent():
    for judge in ("risk", "validation"):
        assert not ALLOWED_IMPORTS[judge] & {"strategy", "backtest", "paper"}
