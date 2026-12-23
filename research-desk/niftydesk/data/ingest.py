"""Download, check and store daily history. Safe to stop and re-run."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from ..core.clock import IST, available_at
from ..core.http import Fetched, ReadOnlyHttp
from ..core.store import Store
from .parsers import BadFile, parse_fo_bhavcopy, parse_index_close, parse_participant_oi
from .schema import create_tables
from .sessions import exchange_calendar

NSE = "https://nsearchives.nseindia.com/content"
UPSTOX_NIFTY_DAILY = "https://api.upstox.com/v2/historical-candle/NSE_INDEX%7CNifty%2050/day"
UDIFF_START = date(2024, 1, 1)


def fo_urls(day: date) -> list[str]:
    """New format first where it exists (it states the lot size), then the old one."""
    month = f"{day:%b}".upper()
    new = f"{NSE}/fo/BhavCopy_NSE_FO_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"
    old = f"{NSE}/historical/DERIVATIVES/{day.year}/{month}/fo{day:%d}{month}{day.year}bhav.csv.zip"
    return [new, old] if day >= UDIFF_START else [old]


# dataset -> (table, candidate URLs, parser)
DATASETS: dict[str, tuple[str, Callable[[date], list[str]], Callable]] = {
    "fo_bhavcopy": ("fo_daily", fo_urls, parse_fo_bhavcopy),
    "index_close": ("index_daily",
                    lambda d: [f"{NSE}/indices/ind_close_all_{d:%d%m%Y}.csv"], parse_index_close),
    "participant_oi": ("participant_oi",
                       lambda d: [f"{NSE}/nsccl/fao_participant_oi_{d:%d%m%Y}.csv"],
                       parse_participant_oi),
}


def append(store: Store, table: str, df: pd.DataFrame, known: datetime, sha: str) -> None:
    """Add rows. Existing rows are never changed; a correction is a newer version."""
    df = df.assign(available_at=known, source_sha256=sha)
    store.con.register("incoming", df)
    try:
        store.con.execute(f"INSERT INTO {table} BY NAME SELECT * FROM incoming")
    finally:
        store.con.unregister("incoming")


def update_calendar(store: Store, http: ReadOnlyHttp, start: date, end: date) -> list[date]:
    """Trading days, from Upstox's NIFTY candles (independent of the NSE files).

    A day's candle can be missing until after midnight, long after NSE's files are out, so
    the last week also comes from the exchange calendar.
    """
    for year in range(start.year, end.year + 1):
        lo, hi = max(start, date(year, 1, 1)), min(end, date(year, 12, 31))
        f = http.get(f"{UPSTOX_NIFTY_DAILY}/{hi}/{lo}")
        store.archive("upstox_daily", f)
        rows = [(c[0][:10], c[4]) for c in json.loads(f.content)["data"]["candles"]]
        if rows:
            store.con.executemany("INSERT OR REPLACE INTO trading_days VALUES (?, ?)", rows)
    session, now = exchange_calendar(http), datetime.now(IST)
    week = [end - timedelta(days=n) for n in range(7)]
    for day in week:
        if day >= start and available_at("fo_bhavcopy", day) <= now and session(day):
            store.con.execute("INSERT INTO trading_days VALUES (?, NULL) ON CONFLICT DO NOTHING", [day])
    # Still no candle a week later: the exchange did not trade after all.
    store.con.execute("DELETE FROM trading_days WHERE nifty_close IS NULL AND day < ?", [week[-1]])
    return [r[0] for r in store.con.execute(
        "SELECT day FROM trading_days WHERE day BETWEEN ? AND ? ORDER BY day", [start, end]
    ).fetchall()]


def _fetch(http: ReadOnlyHttp, urls: list[str]) -> Fetched:
    for url in urls:
        f = http.get(url)
        if f.status != 404:
            break
    return f


def store_file(store: Store, dataset: str, day: date, f: Fetched) -> str:
    """Check and store one downloaded file. Returns its status."""
    table, _, parse = DATASETS[dataset]
    con = store.con
    previous = con.execute(
        "SELECT sha256 FROM ingest_log WHERE dataset = ? AND trade_date = ? AND status = 'loaded'",
        [dataset, day],
    ).fetchone()

    def log(status: str, detail: str = "", sha: str | None = None) -> str:
        con.execute("INSERT OR REPLACE INTO ingest_log VALUES (?, ?, ?, ?, ?)",
                    [dataset, day, status, detail, sha])
        return status

    if f.status != 200:
        if previous:
            return "unchanged"  # keep the good copy we already have
        return log("missing" if f.status == 404 else "error", f"HTTP {f.status} {f.url}")
    if previous and previous[0] == f.sha256:
        return "unchanged"
    sha = store.archive(dataset, f)
    try:
        df = parse(f.content, day)
    except Exception as e:  # any parsing failure means the file is not usable
        reason = str(e) if isinstance(e, BadFile) else f"{type(e).__name__}: {e}"
        return "unchanged" if previous else log("rejected", reason, sha)
    # A changed file is a correction: it was not knowable before we saw it.
    known = f.fetched_at if previous else available_at(dataset, day, f.last_modified)
    con.execute("BEGIN")
    try:
        append(store, table, df, known, sha)
        status = log("loaded", f"{len(df)} rows", sha)
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    return "corrected" if previous else status


def ingest(store: Store, http: ReadOnlyHttp, start: date, end: date, recheck_days: int = 5,
           workers: int = 6, progress: Callable[[str], None] = print) -> Counter:
    """Load every missing file. The most recent `recheck_days` are fetched again to
    pick up corrections."""
    create_tables(store)
    days = update_calendar(store, http, start, end)
    now = datetime.now(IST)
    done = set(store.con.execute(
        "SELECT dataset, trade_date FROM ingest_log WHERE status = 'loaded'").fetchall())
    recent = end - timedelta(days=recheck_days)
    jobs = [
        (dataset, day) for day in days for dataset in DATASETS
        if available_at(dataset, day) <= now and ((dataset, day) not in done or day > recent)
    ]
    totals: Counter = Counter()

    def download(job) -> tuple[str, date, Fetched]:
        dataset, day = job
        return dataset, day, _fetch(http, DATASETS[dataset][1](day))

    def results() -> Iterator[tuple[str, date, Fetched]]:
        with ThreadPoolExecutor(workers) as pool:
            for i in range(0, len(jobs), 60):  # small batches keep memory use low
                yield from pool.map(download, jobs[i:i + 60])

    for n, (dataset, day, f) in enumerate(results(), 1):
        totals[store_file(store, dataset, day, f)] += 1
        if n % 600 == 0 or n == len(jobs):
            progress(f"{n}/{len(jobs)} files, at {day}: {dict(totals)}")
    return totals


def rebuild(store: Store, progress: Callable[[str], None] = print) -> Counter:
    """Recreate the daily tables from the archived raw files, without the network.

    Used after a parser fix. Corrections keep the moment they were first seen.
    """
    create_tables(store)
    days = [r[0] for r in store.con.execute("SELECT day FROM trading_days").fetchall()]
    known = {url: (name, day) for day in days for name in DATASETS for url in DATASETS[name][1](day)}
    files = store.con.execute(
        "SELECT url, path, fetched_at, last_modified FROM source_files ORDER BY fetched_at"
    ).fetchall()
    files = [f for f in files if f[0] in known]
    for name, (table, _, _) in DATASETS.items():
        store.con.execute(f"DELETE FROM {table}")
        store.con.execute("DELETE FROM ingest_log WHERE dataset = ? AND status <> 'missing'", [name])
    totals: Counter = Counter()
    for n, (url, path, fetched_at, last_modified) in enumerate(files, 1):
        f = Fetched(url, 200, Path(path).read_bytes(), fetched_at, last_modified)
        totals[store_file(store, *known[url], f)] += 1
        if n % 1000 == 0 or n == len(files):
            progress(f"{n}/{len(files)} files: {dict(totals)}")
    return totals
