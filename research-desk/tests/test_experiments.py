from datetime import datetime, timezone

import pytest

from niftydesk.core.experiments import Ledger
from niftydesk.core.http import Fetched


@pytest.fixture
def ledger(store):
    return Ledger(store)


@pytest.fixture
def start(store, ledger):
    sha = store.archive("demo", Fetched("https://x", 200, b"d", datetime.now(timezone.utc), None))
    return lambda **kw: ledger.run("demo", "test only", {"n": 1}, kw.get("sources", [sha]))


def events(store):
    return [r[0] for r in store.con.execute(
        "SELECT event FROM experiment_events ORDER BY seq").fetchall()]


def test_every_outcome_is_recorded(store, ledger, start, tmp_path):
    log = tmp_path / "trades.csv"
    log.write_text("trade,1\n")
    with start() as run:
        assert events(store) == ["STARTED"]  # on record before any result exists
        run.finish({"trades": 1}, log)
    with pytest.raises(ZeroDivisionError), start():
        1 / 0
    with start():
        pass
    assert events(store) == [
        "STARTED", "FINISHED", "STARTED", "FAILED", "STARTED", "ABANDONED"]
    assert ledger.trials("demo") == 3
    assert ledger.verify() == []


def test_results_need_real_sources_and_evidence(store, start, tmp_path):
    for sources in ([], ["made-up"]):
        with pytest.raises(ValueError, match="archived"), start(sources=sources):
            pass
    assert events(store) == []
    with pytest.raises(FileNotFoundError), start() as run:
        run.finish({"sharpe": 9.9}, tmp_path / "missing.csv")
    log = tmp_path / "t.csv"
    log.write_text("x")
    with pytest.raises(ValueError), start() as run:
        run.finish({"sharpe": float("nan")}, log)
    assert "FINISHED" not in events(store)


@pytest.mark.parametrize("tamper", [
    "UPDATE experiment_events SET payload = '{}' WHERE seq = 1",
    "DELETE FROM experiment_events WHERE seq = 1",
])
def test_tampering_with_history_is_detected(store, ledger, start, tamper):
    with start():
        pass
    store.con.execute(tamper)
    assert ledger.verify()


def test_changed_evidence_is_detected(ledger, start, tmp_path):
    log = tmp_path / "t.csv"
    log.write_text("pnl,-5")
    with start() as run:
        run.finish({"pnl": -5}, log)
    log.write_text("pnl,500")
    assert "evidence" in ledger.verify()[0]
