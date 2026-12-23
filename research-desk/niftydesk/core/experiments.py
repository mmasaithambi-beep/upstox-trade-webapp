"""Append-only record of every experiment, including the failures.

An experiment is written down *before* it runs, so a bad result cannot quietly
disappear. Each event includes the hash of the one before it, so editing or
deleting an earlier event breaks the chain.

Limit: whoever owns the file could rebuild the whole chain or cut off its tail.
Comparing `head()` with a copy kept elsewhere (component 9 will send it to
Telegram daily) detects that too.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .store import Store

GENESIS = "0" * 64


def _code_version() -> dict:
    def git(*args: str) -> str:
        cwd = Path(__file__).parent
        return subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
        ).stdout.strip()

    try:
        return {"commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain"))}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": True}


def _digest(*parts) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


class Run:
    def __init__(self, ledger: Ledger, experiment_id: str):
        self._ledger = ledger
        self.id = experiment_id
        self.finished = False

    def finish(self, metrics: dict, evidence: Path) -> None:
        """Record results. `evidence` is the file (e.g. trade log) they came from."""
        if self.finished:
            raise RuntimeError("experiment already finished")
        evidence = Path(evidence)
        content = evidence.read_bytes()
        if not content:
            raise ValueError("evidence file is empty")
        self._ledger._append(self.id, "FINISHED", {
            "metrics": metrics,
            "evidence": str(evidence.resolve()),
            "evidence_sha256": hashlib.sha256(content).hexdigest(),
        })
        self.finished = True


class Ledger:
    def __init__(self, store: Store):
        self._con = store.con

    def head(self) -> str:
        row = self._con.execute(
            "SELECT hash FROM experiment_events ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        return row[0] if row else GENESIS

    def contains(self, fingerprint: str) -> bool:
        """Was this (start of a) hash ever part of the record? Compare with a copy kept elsewhere."""
        if len(fingerprint) < 12 or not set(fingerprint) <= set("0123456789abcdef"):
            raise ValueError("a fingerprint is at least 12 characters of 0-9 and a-f")
        return self._con.execute("SELECT count(*) FROM experiment_events WHERE starts_with(hash, ?)",
                                 [fingerprint]).fetchone()[0] > 0

    def _append(self, experiment_id: str, event: str, payload: dict) -> None:
        # allow_nan=False: a NaN Sharpe ratio is a failed run, not a result.
        body = json.dumps(payload, sort_keys=True, allow_nan=False)
        at = datetime.now(timezone.utc).isoformat()
        seq = self._con.execute(
            "SELECT coalesce(max(seq), 0) + 1 FROM experiment_events"
        ).fetchone()[0]
        prev = self.head()
        digest = _digest(seq, experiment_id, event, at, body, prev)
        self._con.execute(
            "INSERT INTO experiment_events VALUES (?, ?, ?, ?, ?, ?, ?)",
            [seq, experiment_id, event, at, body, prev, digest],
        )

    @contextmanager
    def run(self, family: str, hypothesis: str, params: dict, sources: list[str], seed: int = 0):
        """Run one experiment. `sources` are sha256 values of archived input files."""
        known = self._con.execute(
            "SELECT count(*) FROM source_files WHERE list_contains(?, sha256)", [sources]
        ).fetchone()[0]
        if not sources or known != len(set(sources)):
            raise ValueError("every experiment must cite archived source files")
        run = Run(self, uuid.uuid4().hex)
        self._append(run.id, "STARTED", {
            "family": family, "hypothesis": hypothesis, "params": params,
            "sources": sorted(set(sources)), "seed": seed, "code": _code_version(),
        })
        try:
            yield run
        except BaseException as e:
            if not run.finished:
                self._append(run.id, "FAILED", {"error": f"{type(e).__name__}: {e}"})
            raise
        if not run.finished:
            self._append(run.id, "ABANDONED", {})

    def note(self, experiment_id: str, event: str, payload: dict) -> None:
        """Add one event of a long-running record, such as paper trading."""
        if event in ("STARTED", "FINISHED", "FAILED", "ABANDONED"):
            raise ValueError(f"{event} may only be written by run()")
        self._append(experiment_id, event, payload)

    def trials(self, family: str) -> int:
        """How many variants were tried. Validation uses this to discount lucky results."""
        return self._con.execute(
            "SELECT count(*) FROM experiment_events "
            "WHERE event = 'STARTED' AND json_extract_string(payload, '$.family') = ?",
            [family],
        ).fetchone()[0]

    def verify(self) -> list[str]:
        """Problems found in the chain or in evidence files. Empty means intact."""
        problems, prev = [], GENESIS
        rows = self._con.execute("SELECT * FROM experiment_events ORDER BY seq").fetchall()
        for expected, (seq, eid, event, at, body, prev_hash, digest) in enumerate(rows, 1):
            if (
                seq != expected
                or prev_hash != prev
                or digest != _digest(seq, eid, event, at, body, prev_hash)
            ):
                problems.append(f"event {seq}: chain broken")
            prev = digest
            if event == "FINISHED":
                p = json.loads(body)
                path = Path(p["evidence"])
                if (
                    not path.exists()
                    or hashlib.sha256(path.read_bytes()).hexdigest() != p["evidence_sha256"]
                ):
                    problems.append(f"event {seq}: evidence missing or changed ({path})")
        return problems
