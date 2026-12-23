"""Command line entry point: python -m niftydesk <command>"""

from __future__ import annotations

import argparse
import csv
import io
import json
import zipfile
from datetime import date, datetime, timedelta

from .core.clock import IST, available_at
from .core.config import load_settings
from .core.experiments import Ledger
from .core.http import EgressBlocked, ReadOnlyHttp, check_url
from .core.store import Store
from .data.audit import audit, summary
from .data.ingest import ingest
from .data.live import snapshot
from .data.schema import create_tables

NSE = "https://nsearchives.nseindia.com/content"
FORBIDDEN = (
    "https://api.upstox.com/v2/order/place",
    "https://api-hft.upstox.com/v3/order/place",
    "https://api.upstox.com/v2/user/get-funds-and-margin",
    "https://api.upstox.com/v2/portfolio/short-term-positions",
)


def doctor() -> int:
    """Check safety, real data access and stored records. Returns a process exit code."""
    failures = 0

    def report(ok: bool, name: str, detail: str) -> None:
        nonlocal failures
        failures += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")

    for url in FORBIDDEN:
        try:
            check_url(url)
            report(False, "safety", f"reachable: {url}")
        except EgressBlocked:
            report(True, "safety", f"refused before connecting: {url}")

    settings = load_settings()
    http = ReadOnlyHttp(settings.upstox_analytics_token)
    with Store(settings.db_path, settings.raw_dir) as store:
        # Newest day for which NSE has published both files (weekends/holidays give 404).
        today = datetime.now(IST).date()
        for day in (today - timedelta(days=n) for n in range(10)):
            index = http.get(f"{NSE}/indices/ind_close_all_{day:%d%m%Y}.csv")
            fo = http.get(f"{NSE}/fo/BhavCopy_NSE_FO_0_0_0_{day:%Y%m%d}_F_0000.csv.zip")
            if index.status == fo.status == 200:
                break
        else:
            report(False, "NSE archive", "no complete trading day in the last 10 days")
            return 1

        store.archive("index_close", index)
        store.archive("fo_bhavcopy", fo)
        rows = csv.DictReader(io.StringIO(index.content.decode()))
        nse_close = next(
            float(r["Closing Index Value"]) for r in rows if r["Index Name"] == "Nifty 50"
        )
        report(True, "NSE index file", f"{day} Nifty 50 close {nse_close}")

        with zipfile.ZipFile(io.BytesIO(fo.content)) as z, z.open(z.namelist()[0]) as f:
            contracts = [r for r in csv.DictReader(io.TextIOWrapper(f)) if r["TckrSymb"] == "NIFTY"]
        options = [r for r in contracts if r["FinInstrmTp"] == "IDO"]
        traded = sum(int(r["TtlTradgVol"]) > 0 for r in options)
        lots = sorted({r["NewBrdLotQty"] for r in options})
        report(bool(traded), "NSE F&O bhavcopy",
               f"{len(options)} NIFTY options, {traded} traded, lot size {'/'.join(lots)}")

        for name, dataset, f in (("index", "index_close", index), ("F&O", "fo_bhavcopy", fo)):
            rule = available_at(dataset, day, f.last_modified)
            seen = f.last_modified
            report(seen is not None and seen <= rule, "no look-ahead",
                   f"{name} file published {seen.astimezone(IST) if seen else 'unknown'}, "
                   f"usable from {rule}")

        candle = http.get(
            f"https://api.upstox.com/v2/historical-candle/NSE_INDEX%7CNifty%2050/day/{day}/{day}"
        )
        candles = json.loads(candle.content)["data"]["candles"] if candle.status == 200 else []
        if candles:
            store.archive("upstox_candle", candle)
        report(bool(candles) and abs(candles[0][4] - nse_close) < 0.01, "cross-check",
               f"Upstox close {candles[0][4] if candles else 'missing'} vs NSE {nse_close}")

        problems = Ledger(store).verify()
        report(not problems, "experiment ledger", "; ".join(problems) or "intact")
        print("\nFiles received (check these URLs yourself):")
        for f in (index, fo, candle):
            print(f"  {f.url}\n    sha256 {f.sha256}")
    print(f"\n{failures} failure(s)")
    return int(failures > 0)


def run_ingest(args) -> int:
    settings = load_settings()
    end = args.to or datetime.now(IST).date()
    with Store(settings.db_path, settings.raw_dir) as store:
        totals = ingest(store, ReadOnlyHttp(), args.start, end)
    print("Done:", dict(totals) or "nothing new")
    return int(totals["error"] > 0)


def run_audit(args) -> int:
    settings = load_settings()
    failures = 0
    with Store(settings.db_path, settings.raw_dir) as store:
        create_tables(store)
        table = summary(store)
        if table.empty:
            print("No history stored yet. Run: python -m niftydesk ingest")
            return 1
        print(table.to_string(index=False), "\n")
        for check in audit(store):
            failures += len(check.problems) > 0
            print(f"[{'PASS' if check.problems.empty else 'LOOK'}] {check.name}: {check.question}")
            if not check.problems.empty:
                print(f"{len(check.problems)} rows:")
                print(check.problems.head(args.rows).to_string(index=False), "\n")
    return int(failures > 0)


def run_live(args) -> int:
    settings = load_settings()
    with Store(settings.db_path, settings.raw_dir) as store:
        create_tables(store)
        print("\n".join(snapshot(store, ReadOnlyHttp(settings.upstox_analytics_token))))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="niftydesk")
    commands = parser.add_subparsers(required=True)

    p = commands.add_parser("doctor", help="check safety, data access and records")
    p.set_defaults(run=lambda args: doctor())
    p = commands.add_parser("ingest", help="download daily history (safe to re-run)")
    p.add_argument("--start", type=date.fromisoformat, default=date(2019, 1, 1))
    p.add_argument("--to", type=date.fromisoformat)
    p.set_defaults(run=run_ingest)
    p = commands.add_parser("audit", help="check the stored history")
    p.add_argument("--rows", type=int, default=10, help="problem rows to show per check")
    p.set_defaults(run=run_audit)
    p = commands.add_parser("live", help="store a snapshot of current prices")
    p.set_defaults(run=run_live)

    args = parser.parse_args()
    return args.run(args)
