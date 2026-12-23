"""Command line entry point: python -m niftydesk <command>"""

from __future__ import annotations

import argparse
import csv
import io
import json
import secrets
import sys
import time
import webbrowser
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from .anomaly.crypto_context import update_funding
from .anomaly.detect import THRESHOLD, detect, save_scores
from .anomaly.features import FEATURES
from .anomaly.study import Q_LIMIT, passes, run_study
from .core.clock import HOLDOUT_START, IST, OPEN, available_at
from .core.config import Settings, load_settings, save_to_env_file
from .core.experiments import Ledger
from .core.http import EgressBlocked, ReadOnlyHttp, TelegramSender, check_url
from .core.store import Store
from .costs.slippage import MIN_POINTS, SHARE, fill_price
from .data.audit import audit, summary
from .data.collector import collect
from .data.ingest import ingest, rebuild
from .data.live import snapshot
from .data.schema import create_tables
from .data.sessions import exchange_calendar
from .news.collect import update_news
from .news.summary import news_tone, scored_headlines
from .backtest.drill import drill
from .backtest.run import MIN_TRADES, backtest, last_trades, replay_holdout
from .notify.messages import daily_message
from .notify.outbox import add, collect_events, deliver
from .paper.desk import PaperDesk
from .report.facts import gather, newest_day, short_text
from .report.page import render
from .risk.desk import RiskDesk
from .strategy.build import Proposal, propose
from .strategy.generate import generate, stored
from .strategy.market import market_states
from .validation.judge import judge, open_holdout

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
        # Newest day that both NSE and Upstox have published. Weekends and holidays give
        # 404, and Upstox adds a day's candle some time after NSE's files appear.
        today = datetime.now(IST).date()
        for day in (today - timedelta(days=n) for n in range(10)):
            index = http.get(f"{NSE}/indices/ind_close_all_{day:%d%m%Y}.csv")
            fo = http.get(f"{NSE}/fo/BhavCopy_NSE_FO_0_0_0_{day:%Y%m%d}_F_0000.csv.zip")
            candle = http.get("https://api.upstox.com/v2/historical-candle/"
                              f"NSE_INDEX%7CNifty%2050/day/{day}/{day}")
            candles = (json.loads(candle.content)["data"]["candles"]
                       if candle.status == 200 else [])
            if index.status == fo.status == 200 and candles:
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

        store.archive("upstox_candle", candle)
        report(abs(candles[0][4] - nse_close) < 0.01, "cross-check",
               f"Upstox close {candles[0][4]} vs NSE {nse_close}")

        problems = Ledger(store).verify()
        report(not problems, "experiment ledger", "; ".join(problems) or "intact")
        print("\nFiles received (check these URLs yourself):")
        for f in (index, fo, candle):
            print(f"  {f.url}\n    sha256 {f.sha256}")
    print(f"\n{failures} failure(s)")
    return int(failures > 0)


def crypto_line(store: Store) -> str:
    """Update BTC funding if possible. It is optional, so failure is only reported."""
    try:
        return f"BTC funding: {update_funding(store, ReadOnlyHttp())} new settlements"
    except ImportError:
        return "BTC funding: skipped, ccxt is not installed"
    except OSError as e:  # includes network failures and location restrictions
        return f"BTC funding: skipped, {str(e)[:160]}"


def notify(store: Store, settings: Settings, daily: str | None = None) -> list[str]:
    """Send what is due, if Telegram is set up. `daily` adds the day's check: "" if all went
    well, else what failed. Never raises, because a message must not stop the desk's work."""
    if not (settings.telegram_bot_token and settings.telegram_chat_id):
        return []
    try:
        now = datetime.now(IST)
        collect_events(store, now)
        if daily is not None:
            try:
                open_today = exchange_calendar(ReadOnlyHttp())(now.date()) is not None
            except Exception:
                open_today = None
            add(store, now, f"daily:{now:%Y-%m-%d}", daily_message(store, now, open_today, daily))
        sender = TelegramSender(settings.telegram_bot_token)
        return deliver(store, lambda: datetime.now(IST),
                       lambda text: sender.send(settings.telegram_chat_id, text))
    except Exception as e:
        return [f"telegram: skipped, {type(e).__name__}: {e}"]


def run_ingest(args) -> int:
    settings = load_settings()
    end = args.to or datetime.now(IST).date()
    failure = "The download of NSE files stopped with an error"
    with Store(settings.db_path, settings.raw_dir) as store:
        create_tables(store)
        try:
            totals = ingest(store, ReadOnlyHttp(), args.start, end)
            print("Done:", dict(totals) or "nothing new")
            print(crypto_line(store))
            failure = f"{totals['error']} NSE files could not be downloaded" if totals["error"] else ""
        finally:
            # The scheduled evening run reports the day; earlier runs by hand do not.
            evening = datetime.now(IST).hour >= 20
            print("\n".join(notify(store, settings, failure if evening else None)))
    return int(totals["error"] > 0)


def run_telegram(args) -> int:
    settings = load_settings()
    try:
        sender = TelegramSender(settings.telegram_bot_token or "")
    except ValueError as e:
        print(f"TELEGRAM_BOT_TOKEN in the .env file: {e}")
        return 1
    if args.setup:
        code = f"{secrets.randbelow(10**6):06d}"
        print(f"In Telegram, open your bot, press Start, and send it this code: {code}")
        chat = None
        for _ in range(100):  # five minutes
            try:
                if chat := sender.find_chat(code):
                    break
            except ConnectionError as e:
                print(e)
                if "401" in str(e) or "404" in str(e):
                    print("Telegram does not know this bot key. Copy it again from BotFather.")
                    return 1
            time.sleep(3)
        if not chat:
            print("The code did not arrive. Run this again to get a new one.")
            return 1
        save_to_env_file("TELEGRAM_CHAT_ID", chat)
        settings = load_settings()
    if not settings.telegram_chat_id:
        print("Run this first: python -m niftydesk telegram --setup")
        return 1
    try:
        sender.send(settings.telegram_chat_id,
                    "NIFTY research desk connected.\nIt sends paper trades, risk stops and a check "
                    "every evening. If no check arrives by 21:45, the computer was off or the desk "
                    "has a problem.\nIt never takes commands.")
    except ConnectionError as e:
        print(e)
        return 1
    with Store(settings.db_path, settings.raw_dir) as store:
        print("\n".join(["Sent. Check your phone.", *notify(store, settings)]))
    return 0


def run_fingerprint(args) -> int:
    settings = load_settings()
    with Store(settings.db_path, settings.raw_dir) as store:
        ledger = Ledger(store)
        try:
            found = ledger.contains(args.fingerprint.lower())
        except ValueError as e:
            print(e)
            return 1
        intact = not ledger.verify()
    print("Found: the record still contains everything up to that message" if found and intact else
          "NOT FOUND: the record was replaced or cut short" if not found else
          "Found, but the record has other problems. Run `doctor`.")
    return int(not (found and intact))


def run_rebuild(args) -> int:
    settings = load_settings()
    with Store(settings.db_path, settings.raw_dir) as store:
        rebuild(store)
    return 0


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


def run_show(args) -> int:
    """Print one day's stored figures beside the files they came from."""
    settings = load_settings()
    with Store(settings.db_path, settings.raw_dir) as store:
        create_tables(store)

        def show(title: str, sql: str) -> None:
            table = store.con.execute(sql, {"d": args.day}).df()
            print(f"{title}\n{table.to_string(index=False) if len(table) else '  none stored'}\n")

        show("Index", "SELECT name, open, high, low, close, available_at FROM index_daily "
                      "WHERE trade_date = $d ORDER BY name DESC")
        show("Futures", "SELECT expiry, open, high, low, close, contracts, oi_units, lot_size "
                        "FROM fo_daily WHERE trade_date = $d AND kind = 'FUT' ORDER BY expiry")
        show("Options nearest the money, first expiry", """
            SELECT expiry, strike, option_type, open, high, low, close, contracts, oi_units
            FROM fo_daily WHERE trade_date = $d AND kind = 'OPT' AND expiry > $d
            QUALIFY dense_rank() OVER (ORDER BY expiry) = 1 AND dense_rank() OVER (
                PARTITION BY expiry ORDER BY abs(strike - (SELECT max(close) FROM index_daily
                WHERE trade_date = $d AND name = 'NIFTY 50')), strike) <= 3
            ORDER BY strike, option_type""")
        print("Source files")
        for url, sha in store.con.execute(
            "SELECT url, sha256 FROM ingest_log JOIN source_files USING (sha256) "
            "WHERE trade_date = $d AND status = 'loaded' ORDER BY url", {"d": args.day}).fetchall():
            print(f"  {url}\n    sha256 {sha}")
    return 0


def run_live(args) -> int:
    settings = load_settings()
    with Store(settings.db_path, settings.raw_dir) as store:
        create_tables(store)
        _, lines = snapshot(store, ReadOnlyHttp(settings.upstox_analytics_token))
    print("\n".join(lines))
    return 0


def write_report(store: Store, settings: Settings, calendar, day: date | None = None
                 ) -> tuple[Path, dict] | None:
    """Save the report for `day`, by default the newest complete session."""
    newest = newest_day(store)
    day = day or newest
    if day is None or not store.con.execute(
            "SELECT count(*) FROM index_daily WHERE trade_date = ?", [day]).fetchone()[0]:
        return None
    now = datetime.now(IST)
    at = now if day == newest else min(now, datetime.combine(day + timedelta(days=1), OPEN, IST))
    save_scores(store, detect(store.as_of(now)))
    view, since = store.as_of(at), at - timedelta(hours=24)
    news = scored_headlines(view, since)
    drivers = news[(news["kind"] == "driver") & (news["tone"] != 0)].iloc[::-1].head(12)
    try:
        expected = next(d for n in range(1, 15) if calendar(d := now.date() - timedelta(days=n)))
    except Exception:
        expected = None
    facts = gather(store, day, now, min(expected, day) if expected and day != newest else expected,
                   news_tone(view, since), drivers[["title", "tone"]].to_dict("records"), FEATURES,
                   (MIN_POINTS, SHARE))
    folder = settings.data_dir / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{day}.html"
    path.write_text(render(facts, THRESHOLD), encoding="utf-8")
    return path, facts


def morning(settings: Settings, calendar) -> None:
    """Before the open: fetch what NSE published late, then report on the last session.

    NSE's index file appears at about 23:20, after the evening download. Paper trading needs
    it, so this must run before the day's collecting. Failures are shown, never raised.
    """
    try:
        with Store(settings.db_path, settings.raw_dir) as store:
            create_tables(store)
            # Only recent days, so a long backlog cannot hold up the live quotes.
            today = datetime.now(IST).date()
            print("Morning download:", dict(ingest(store, ReadOnlyHttp(), today - timedelta(days=10),
                                                   today)) or "nothing new")
    except Exception as e:
        print(f"Morning download failed: {type(e).__name__}: {e}")
    try:
        with Store(settings.db_path, settings.raw_dir) as store:
            create_tables(store)
            if done := write_report(store, settings, calendar):
                path, facts = done
                print(f"Report: {path}")
                if settings.telegram_bot_token and settings.telegram_chat_id:
                    add(store, datetime.now(IST), f"report:{facts['day']}", short_text(facts))
                print("\n".join(notify(store, settings)))
    except Exception as e:
        print(f"Report failed: {type(e).__name__}: {e}")


def run_report(args) -> int:
    settings = load_settings()
    with Store(settings.db_path, settings.raw_dir) as store:
        create_tables(store)
        done = write_report(store, settings, exchange_calendar(ReadOnlyHttp()), args.day)
    if not done:
        print("No stored session for that day. Run `ingest` first.")
        return 1
    path, facts = done
    print(short_text(facts), *(f"! {a}" for a in facts["attention"]), f"\nSaved: {path}", sep="\n")
    if args.open:
        webbrowser.open(path.resolve().as_uri())
    return 0


def run_collect(args) -> int:
    settings = load_settings()
    http = ReadOnlyHttp(settings.upstox_analytics_token)
    calendar = exchange_calendar(http)
    morning(settings, calendar)

    def take() -> tuple[bool, list[str]]:
        # Opened per snapshot, so other commands can use the database in between.
        with Store(settings.db_path, settings.raw_dir) as store:
            create_tables(store)
            is_open, lines = snapshot(store, http)
            if is_open:
                try:
                    lines += PaperDesk(store, calendar).step(datetime.now(IST))
                except Exception as e:  # quotes must still be collected
                    lines.append(f"paper: skipped, {type(e).__name__}: {e}")
            lines += notify(store, settings)
            return is_open, lines

    collect(take, args.every, log=lambda line: print(line, flush=True))
    return 0


def run_anomalies(args) -> int:
    settings = load_settings()
    with Store(settings.db_path, settings.raw_dir) as store:
        create_tables(store)
        scores = detect(store.as_of(datetime.now(IST)))
        save_scores(store, scores)
    day = args.day or scores["trade_date"].max().date()
    today = scores[scores["trade_date"].dt.date == day].copy()
    if today.empty:
        print(f"No scores for {day}: not a trading day, or its data is not public yet")
        return 1
    print(f"Anomalies for {day}. Score is the distance from usual; {today['flagged'].sum()} flagged\n")
    today["flag"] = today["flagged"].map({True: "<<<", False: ""})
    today["meaning"] = today["feature"].map(FEATURES)
    print(today[["feature", "value", "usual", "score", "flag", "meaning"]]
          .to_string(index=False, float_format="%.2f"))
    counts = scores.groupby("feature")["flagged"].agg(["size", "sum", "mean"])
    print("\nHow often each measure is flagged since 2019")
    for name, (days, flags, share) in counts.iterrows():
        print(f"  {name:18} {int(flags):4} of {int(days)} days ({share:.1%})")
    return 0


def run_news(args) -> int:
    settings = load_settings()
    with Store(settings.db_path, settings.raw_dir) as store:
        create_tables(store)
        if not args.no_update:
            print("\n".join(update_news(store, ReadOnlyHttp())), "\n")
            print("\n".join(notify(store, settings)))  # retries anything that failed earlier
        now = datetime.now(IST)
        start = now - timedelta(hours=args.hours)
        tone = news_tone(store.as_of(now), start)
        d = scored_headlines(store.as_of(now), start)
    print(f"{now:%d %b %H:%M} IST: {tone['headlines']} distinct headlines first seen in the last "
          f"{args.hours:g} hours")
    for kind, note in (("driver", "oil, RBI, Fed, FII flows and so on"),
                       ("recap", "restates price; not a signal")):
        value = tone[f"{kind}_tone"]
        shown = f"{value:+.2f}" if value is not None else "too few"
        print(f"  {kind} tone {shown} from {tone[f'{kind}_count']} ({note})")
    print("\nDrivers, newest first (-1 bad for NIFTY, +1 good)")
    for r in d[(d["kind"] == "driver") & (d["tone"] != 0)].iloc[::-1].head(args.rows).itertuples():
        print(f"  {r.tone:+.1f}  {r.title[:95]}  [{r.why}]")
    return 0


def run_generate(args) -> int:
    settings = load_settings()
    with Store(settings.db_path, settings.raw_dir) as store:
        create_tables(store)
        rows, experiment = generate(store, settings.data_dir / "evidence", args.count, args.seed)
    for usable in (True, False):
        chosen = [r for r in rows if bool(r["problem"]) != usable]
        print(f"\n{len(chosen)} {'usable' if usable else 'set aside'}")
        for r in sorted(chosen, key=lambda r: r["idea"]):
            print(f"  {r['strategy_id']}  {r['idea']}: {r['describe']}")
            print(f"              {r['problem'] or str(r['trades']) + ' possible trades'}; for one "
                  f"lot, typical premium Rs {r['median_premium']}, worst case Rs {r['median_worst']}")
    print(f"\nRecorded as experiment {experiment}. None of these has been tested for profit.")
    return 0


def run_backtest(args) -> int:
    settings = load_settings()
    with Store(settings.db_path, settings.raw_dir) as store:
        create_tables(store)
        rows = backtest(store, settings.data_dir / "evidence")
    if not rows:
        print("No strategies stored. Run `generate` first.")
        return 1
    print("One lot per trade, data before", HOLDOUT_START, "only. Rupees.\n")
    print(f"{'strategy':<11}{'trades':>6}{'wins':>6}{'gross':>9}{'slippage':>9}{'charges':>9}"
          f"{'NET':>9}{'2x slip':>9}{'drawdown':>9}{'t':>6}  idea")
    for r in sorted(rows, key=lambda r: -r.get("net", 0)):
        if not r["trades"]:
            print(f"{r['strategy_id']:<11}{0:>6}  no trades: {r['not_traded']}")
            continue
        few = "  (too few trades to judge)" if r["trades"] < MIN_TRADES else ""
        print(f"{r['strategy_id']:<11}{r['trades']:>6}{r['wins'] / r['trades']:>6.0%}{r['gross']:>9,}"
              f"{r['slippage']:>9,}{r['charges']:>9,}{r['net']:>9,}{r['net_double_slippage']:>9,}"
              f"{r['drawdown']:>9,}{r['t'] or 0:>6.2f}  {r['idea']}: {r['describe']}{few}")
    print(f"\n{sum(r.get('net', 0) > 0 for r in rows)} of {len(rows)} made money after costs. "
          "Some would by luck alone; none is accepted until component 6 has checked it.")
    return 0


def run_trades(args) -> int:
    settings = load_settings()
    with Store(settings.db_path, settings.raw_dir) as store:
        trades = last_trades(store, args.strategy)
    if trades is None:
        print("No finished backtest for that strategy")
        return 1
    for t in trades:
        print(f"decided {t['decided']}, in {t['entered']}, out {t['exited']} ({t['why']}), "
              f"{t['quantity']} units: gross {t['gross']:,.0f}, slippage {t['slippage']:,.0f}, "
              f"charges {t['charges']:,.0f}, NET {t['net']:,.0f}")
        for side, kind, strike, a, b in t["legs"]:
            print(f"    {'BUY ' if side > 0 else 'SELL'} {t['expiry']} {strike:g} {kind}: "
                  f"{a} -> {b:g}")
    return 0


def run_validate(args) -> int:
    settings = load_settings()
    evidence = settings.data_dir / "evidence"
    with Store(settings.db_path, settings.raw_dir) as store:
        create_tables(store)
        rows = judge(store, evidence)
        if not rows:
            print("Nothing to judge. Run `generate` and `backtest` first.")
            return 1
        print(f"{sum(r['trades'] for r in rows):,} trades of {len(rows)} strategies re-checked: "
              f"{sum(len(r['problems']) for r in rows)} problems\n")
        print(f"{'strategy':<11}{'net':>9}{'t':>7}{'luck':>7}  verdict")
        for r in sorted(rows, key=lambda r: r["luck"]):
            shown = ">99%" if r["luck"] > 0.99 else f"{r['luck']:.0%}"
            print(f"{r['strategy_id']:<11}{r['net']:>9,}{r['t']:>7.2f}{shown:>7}  "
                  f"{'; '.join(r['reasons']) or 'PASSED'}")
            for problem in r["problems"]:
                print(f"    {problem}")
        passed = [r["strategy_id"] for r in sorted(rows, key=lambda r: r["luck"]) if not r["reasons"]]
        print(f"\n{len(passed)} of {len(rows)} passed on data before {HOLDOUT_START}. "
              "'luck' is the chance that the best of this many worthless strategies looks as good.")
        if not passed:
            print("The 2025-26 data stays unopened.")
        elif not args.open_holdout:
            print("Each may be tested ONCE on the 2025-26 data: validate --open-holdout")
        for strategy in passed if args.open_holdout else []:
            try:
                r = open_holdout(store, strategy, lambda s=strategy: replay_holdout(store, s), evidence)
            except PermissionError as e:
                print(e)
                continue
            print(f"{strategy} on unseen data: {r['trades']} trades, net {r['net']:,}, luck "
                  f"{r['luck']:.1%} (needs {r['max_luck']:.1%}): "
                  f"{'; '.join(r['reasons']) or 'PASSED'}")
    return 0


def run_risk(args) -> int:
    settings = load_settings()
    with Store(settings.db_path, settings.raw_dir) as store:
        desk, now = RiskDesk(store), datetime.now(IST)
        try:
            if args.halt:
                desk.halt(now, args.halt)
            if args.resume:
                desk.resume(now, args.resume)
        except ValueError as e:
            print(e)
            return 1
        print(f"Paper account of Rs {desk.account.capital:,.0f}. Limits in rupees:")
        for name, rupees in desk.limits().items():
            print(f"  {name:<18}{rupees:>9,.0f}")
        why = desk.halted()
        print(f"New trades: {'HALTED (' + why + ')' if why else 'allowed, if within the limits'}")
        if not args.drill:
            return 0
        ids = [s.id for _, s in stored(store)]
        trades = {i: t for i in ids if (t := last_trades(store, i))}
        if not trades:
            print("Run `generate` and `backtest` first.")
            return 1
        results = drill(store, trades)
    print(f"\nDrill: all {len(trades)} strategies at once, before {HOLDOUT_START}. Rupees.")
    for title, r in results:
        print(f"\n{title}:\n  {r['allowed']:,} of {r['asked']:,} trades allowed\n"
              f"  most open risk {r['most_open_risk']:,.0f}, worst trade {r['worst_trade']:,.0f}, "
              f"worst day {r['worst_day']:,.0f}\n  lowest equity {r['low']:,.0f}, "
              f"final {r['end']:,.0f}, days without a price {r['unpriced_days']}\n"
              f"  halted on: {', '.join(r['halts']) or 'never'}\n  refusals by reason:")
        for reason, n in r["refused"].most_common():
            print(f"    {n:>6,}  {reason}")
    return 0


def run_paper(args) -> int:
    settings = load_settings()
    http = ReadOnlyHttp(settings.upstox_analytics_token)
    with Store(settings.db_path, settings.raw_dir) as store:
        create_tables(store)
        desk = PaperDesk(store, exchange_calendar(http))
        for line in desk.settle(datetime.now(IST)):
            print(line)
    if not desk.strategies:
        print("Nothing to follow yet. Run `generate` first.")
        return 1
    print("PAPER ONLY: pretend money. No order is ever sent.\n\nFollowing:")
    for strategy, (label, spec) in desk.strategies.items():
        last = max((d for s, d in desk.done if s == strategy), default=None)
        print(f"  {strategy} [{label.upper()}] {spec.describe()}\n      last decision: "
              + (f"{last}, {desk.done[strategy, last]}" if last else "none yet"))
    halted = desk.risk.halted()
    print(f"\nCash Rs {desk.cash():,.0f}, new trades {'HALTED: ' + halted if halted else 'allowed'}")
    closed = [t for t in desk.trades.values() if t.closed]
    print(f"{len(desk.open_trades())} open, {len(closed)} closed, closed trades net "
          f"Rs {sum(t.net for t in closed):,.0f}")
    paid = assumed = 0.0
    for t in desk.trades.values():
        print(f"\n{t.id} [{t.label}] opened {t.opened:%d %b %H:%M}, expiry {t.expiry}, "
              + (f"closed {t.closed} ({t.why}), NET Rs {t.net:,.0f}" if t.closed else "OPEN"))
        for i, g in enumerate(t.legs):
            print(f"    {'BUY ' if g.side > 0 else 'SELL'} {t.quantity} x {g.strike:g} "
                  f"{g.option_type} @ {g.price}" + (f" -> {t.out[i]:g}" if t.closed else ""))
            fills = [(g.side, g.price, t.mids[i])]
            fills += [(-g.side, t.out[i], t.out_mids[i])] if t.out_mids else []
            for side, price, mid in fills:
                paid += abs(price - mid)
                assumed += abs(fill_price(side, mid) - mid)
    if assumed:
        print(f"\nReal bid-ask cost so far: {paid / assumed:.0%} of what the backtest assumes")
    return 0


def run_ideas(args) -> int:
    """What each usable strategy would do next. For inspection only."""
    settings = load_settings()
    with Store(settings.db_path, settings.raw_dir) as store:
        create_tables(store)
        now = datetime.now(IST)
        at = datetime.combine(args.day + timedelta(days=1), OPEN, IST) if args.day else now
        states = market_states(store.as_of(min(at, now)), since=at.date() - timedelta(days=15))
        specs = stored(store)
    if not states:
        print("No market data for that time")
        return 1
    state = states[-1]
    print(f"Using the close of {state.day}: NIFTY {state.spot}, VIX {state.vix}\n")
    waiting = 0
    for idea, spec in specs:
        p = propose(spec, state)
        if not isinstance(p, Proposal):
            waiting += 1
            continue
        best = "unlimited" if p.best_case == float("inf") else f"Rs {p.best_case:,.0f}"
        print(f"{spec.id}  {idea}: {spec.describe()}")
        for leg in p.legs:
            print(f"    {'BUY ' if leg.side > 0 else 'SELL'} {leg.expiry} {leg.strike:g} "
                  f"{leg.option_type} @ {leg.price}")
        print(f"    one lot of {p.lot_size}: worst Rs {p.worst_case:,.0f}, best {best}, before costs\n")
    print(f"{waiting} strategies would not trade. NONE HAS BEEN VALIDATED: do not act on them.")
    return 0


def run_crypto(args) -> int:
    settings = load_settings()
    with Store(settings.db_path, settings.raw_dir) as store:
        create_tables(store)
        print(crypto_line(store))
    return 0


def run_study_command(args) -> int:
    settings = load_settings()
    with Store(settings.db_path, settings.raw_dir) as store:
        create_tables(store)
        results, experiment = run_study(store, settings.data_dir / "evidence")
        trials = Ledger(store).trials("anomaly_event_study")
    print(f"Next session after a flag, using data before {HOLDOUT_START} only\n")
    print(results.to_string(index=False, float_format="%.3f", na_rep="-"))
    found = int((results["q"] <= Q_LIMIT).sum())
    print(f"\n{found} of {results['p'].notna().sum()} tests pass q <= {Q_LIMIT}; "
          f"{int(passes(results).sum())} of them hold without the 2020 crash")
    print(f"Recorded as experiment {experiment} (run {trials} of this study)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="niftydesk")
    parser.add_argument("--log", help="append output to this file instead of the screen")
    commands = parser.add_subparsers(required=True)

    p = commands.add_parser("doctor", help="check safety, data access and records")
    p.set_defaults(run=lambda args: doctor())
    p = commands.add_parser("ingest", help="download daily history (safe to re-run)")
    p.add_argument("--start", type=date.fromisoformat, default=date(2019, 1, 1))
    p.add_argument("--to", type=date.fromisoformat)
    p.set_defaults(run=run_ingest)
    p = commands.add_parser("rebuild", help="recreate tables from archived files (offline)")
    p.set_defaults(run=run_rebuild)
    p = commands.add_parser("audit", help="check the stored history")
    p.add_argument("--rows", type=int, default=10, help="problem rows to show per check")
    p.set_defaults(run=run_audit)
    p = commands.add_parser("show", help="one day's stored figures and their source files")
    p.add_argument("day", type=date.fromisoformat)
    p.set_defaults(run=run_show)
    p = commands.add_parser("live", help="store a snapshot of current prices")
    p.set_defaults(run=run_live)

    p = commands.add_parser("collect", help="store snapshots until the market closes")
    p.add_argument("--every", type=float, default=5, help="minutes between snapshots")
    p.set_defaults(run=run_collect)
    p = commands.add_parser("news", help="collect headlines and show their tone")
    p.add_argument("--hours", type=float, default=24)
    p.add_argument("--rows", type=int, default=15, help="driver headlines to list")
    p.add_argument("--no-update", action="store_true", help="only show what is stored")
    p.set_defaults(run=run_news)
    p = commands.add_parser("generate", help="propose and screen option strategies")
    p.add_argument("--count", type=int, default=45)
    p.add_argument("--seed", type=int, default=1)
    p.set_defaults(run=run_generate)
    p = commands.add_parser("ideas", help="show what each strategy would do (not validated)")
    p.add_argument("--day", type=date.fromisoformat, help="as if on the morning after this day")
    p.set_defaults(run=run_ideas)
    commands.add_parser("backtest", help="replay the usable strategies before 2025, with costs"
                        ).set_defaults(run=run_backtest)
    p = commands.add_parser("report", help="write the report for the newest complete session")
    p.add_argument("--day", type=date.fromisoformat)
    p.add_argument("--open", action="store_true", help="show it in your web browser")
    p.set_defaults(run=run_report)
    p = commands.add_parser("telegram", help="send a test message to your phone")
    p.add_argument("--setup", action="store_true", help="connect your chat first")
    p.set_defaults(run=run_telegram)
    p = commands.add_parser("fingerprint", help="is a fingerprint from Telegram in the record?")
    p.add_argument("fingerprint")
    p.set_defaults(run=run_fingerprint)
    commands.add_parser("paper", help="paper trades and what was decided"
                        ).set_defaults(run=run_paper)
    p = commands.add_parser("risk", help="risk limits, halts and a stress drill")
    p.add_argument("--halt", metavar="WHY", help="stop all new paper trades")
    p.add_argument("--resume", metavar="REVIEW", help="end a halt, saying what you reviewed")
    p.add_argument("--drill", action="store_true", help="test the limits on past trades")
    p.set_defaults(run=run_risk)
    p = commands.add_parser("validate", help="independent verdict on every backtested strategy")
    p.add_argument("--open-holdout", action="store_true",
                   help="test strategies that passed on 2025-26 data, once ever")
    p.set_defaults(run=run_validate)
    p = commands.add_parser("trades", help="every trade in a strategy's latest backtest")
    p.add_argument("strategy")
    p.set_defaults(run=run_trades)
    p = commands.add_parser("crypto", help="update BTC funding history (needs ccxt)")
    p.set_defaults(run=run_crypto)
    p = commands.add_parser("anomalies", help="score the latest day, or --day")
    p.add_argument("--day", type=date.fromisoformat)
    p.set_defaults(run=run_anomalies)
    p = commands.add_parser("study", help="test what anomalies say about the next session")
    p.set_defaults(run=run_study_command)

    args = parser.parse_args()
    if args.log:  # used by scheduled tasks, which have no window
        sys.stdout = sys.stderr = open(args.log, "a", encoding="utf-8", buffering=1)
        print(f"\n--- {datetime.now(IST):%Y-%m-%d %H:%M} {' '.join(sys.argv[1:])}")
    return args.run(args)
