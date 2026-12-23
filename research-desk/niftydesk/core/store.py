"""DuckDB storage: file provenance, and point-in-time reads."""

from __future__ import annotations

import re
from datetime import datetime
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

    def read(self, table: str) -> pd.DataFrame:
        """Rows available by `at`; where a row was revised, the latest known version."""
        row = self._store.con.execute(
            "SELECT keys FROM pit_tables WHERE name = ?", [table]
        ).fetchone()
        if row is None:
            raise KeyError(f"{table!r} is not a registered point-in-time table")
        keys = ", ".join(_ident(k) for k in row[0])
        return self._store.con.execute(
            f"""SELECT * FROM {_ident(table)} WHERE available_at <= ?
                QUALIFY row_number() OVER (PARTITION BY {keys} ORDER BY available_at DESC) = 1
                ORDER BY {keys}""",
            [self.at],
        ).df()


class Store:
    def __init__(self, db_path: Path | str, raw_dir: Path):
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.raw_dir = raw_dir
        self.con = duckdb.connect(str(db_path))
        self.con.execute("SET TimeZone = 'Asia/Kolkata'")
        self.con.execute(_SCHEMA)

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc) -> None:
        self.con.close()

    def archive(self, dataset: str, f: Fetched) -> str:
        """Keep the exact bytes received and record where they came from."""
        if f.status != 200:
            raise ValueError(f"refusing to archive HTTP {f.status} from {f.url}")
        path = self.raw_dir / _ident(dataset) / f.sha256
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f.content)
        self.con.execute(
            "INSERT INTO source_files VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            [f.sha256, dataset, f.url, len(f.content), f.fetched_at, f.last_modified, str(path)],
        )
        return f.sha256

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
