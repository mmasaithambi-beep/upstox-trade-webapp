"""DuckDB storage: file provenance, and point-in-time reads."""

from __future__ import annotations

import gzip
import re
import time
from datetime import date, datetime, timezone
from pathlib import Path

import duckdb
import pandas as pd

from .clock import require_aware
from .http import Fetched

_SCHEMA = """
CREATE TABLE IF NOT EXISTS source_files (
    sha256 VARCHAR PRIMARY KEY, dataset VARCHAR NOT NULL, url VARCHAR NOT NULL,
    bytes BIGINT NOT NULL, fetched_at TIMESTAMPTZ NOT NULL,
    last_modified TIMESTAMPTZ, path VARCHAR NOT NULL
);
CREATE TABLE IF NOT EXISTS pit_tables (name VARCHAR PRIMARY KEY, keys VARCHAR[] NOT NULL);
CREATE TABLE IF NOT EXISTS experiment_events (
    seq BIGINT PRIMARY KEY, experiment_id VARCHAR NOT NULL, event VARCHAR NOT NULL,
    recorded_at VARCHAR NOT NULL, payload VARCHAR NOT NULL,
    prev_hash VARCHAR NOT NULL, hash VARCHAR NOT NULL
);
"""


def _ident(name: str) -> str:
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", name):
        raise ValueError(f"bad identifier: {name!r}")
    return name


class AsOfView:
    """All a strategy ever receives: the data as it was knowable at one moment."""

    def __init__(self, store: Store, at: datetime):
        self._store = store
        self.at = require_aware(at)

    def read(self, table: str, since: date | None = None,
             columns: list[str] | None = None, **equals) -> pd.DataFrame:
        """Rows available by `at`; where a row was revised, the latest known version.

        `since` limits trade_date. `equals` filters on key columns only: filtering on
        a value could hide a correction and bring back the row it replaced.
        """
        row = self._store.con.execute(
            "SELECT keys FROM pit_tables WHERE name = ?", [table]
        ).fetchone()
        if row is None:
            raise KeyError(f"{table!r} is not a registered point-in-time table")
        if not equals.keys() <= set(row[0]) or (since and "trade_date" not in row[0]):
            raise ValueError(f"can only filter {table} on its keys: {row[0]}")
        where, values = ["available_at <= ?"], [self.at]
        if since:
            where.append("trade_date >= ?")
            values.append(since)
        for column, value in equals.items():
            where.append(f"{_ident(column)} = ?")
            values.append(value)
        keys = ", ".join(_ident(k) for k in row[0])
        return self._store.con.execute(
            f"""SELECT {", ".join(map(_ident, columns)) if columns else "*"}
                FROM {_ident(table)} WHERE {" AND ".join(where)}
                QUALIFY row_number() OVER (PARTITION BY {keys} ORDER BY available_at DESC) = 1
                ORDER BY {keys}""",
            values,
        ).df()


class Store:
    def __init__(self, db_path: Path | str, raw_dir: Path, wait_seconds: float = 60):
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.raw_dir = raw_dir
        # DuckDB allows one program at a time. Scheduled tasks overlap briefly, so wait.
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                self.con = duckdb.connect(str(db_path))
                break
            except duckdb.IOException:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(1)
        self.con.execute("SET TimeZone = 'Asia/Kolkata'")
        self.con.execute(_SCHEMA)

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc) -> None:
        self.con.close()

    def archive(self, dataset: str, f: Fetched, compress: bool = False) -> str:
        """Keep the exact bytes received and record where they came from.

        `compress` gzips the file on disk (named .gz); the sha256 is of the original."""
        if f.status != 200:
            raise ValueError(f"refusing to archive HTTP {f.status} from {f.url}")
        path = self.raw_dir / _ident(dataset) / (f.sha256 + (".gz" if compress else ""))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(f.content) if compress else f.content)
        self.con.execute(
            "INSERT INTO source_files VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            [f.sha256, dataset, f.url, len(f.content), f.fetched_at, f.last_modified, str(path)],
        )
        return f.sha256

    def manifest(self, shas: set[str]) -> str:
        """Archive a list of source files as one source, so an experiment that used
        thousands of files can cite a single hash."""
        known = self.con.execute(
            "SELECT count(*) FROM source_files WHERE list_contains(?, sha256)", [sorted(shas)]
        ).fetchone()[0]
        if not shas or known != len(shas):
            raise ValueError("a manifest may only list archived source files")
        content = "\n".join(sorted(shas)).encode()
        return self.archive("manifest", Fetched(
            "manifest:" + str(len(shas)), 200, content, datetime.now(timezone.utc), None))

    def register_pit_table(self, table: str, keys: list[str]) -> None:
        """Mark a table as readable through AsOfView. `keys` identify one logical row."""
        columns = {
            name: kind
            for name, kind in self.con.execute(
                "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = ?",
                [_ident(table)],
            ).fetchall()
        }
        if columns.get("available_at") != "TIMESTAMP WITH TIME ZONE":
            raise ValueError(f"{table} needs an available_at TIMESTAMPTZ column")
        if not keys or not set(keys) <= columns.keys():
            raise ValueError(f"{table} lacks key columns {keys}")
        self.con.execute("INSERT OR REPLACE INTO pit_tables VALUES (?, ?)", [table, keys])

    def as_of(self, at: datetime) -> AsOfView:
        return AsOfView(self, at)
