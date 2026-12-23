"""python3 -m paper_trader once | run [--minutes N] | serve [--port 8000]"""
import argparse, functools, http.server, os, sys, time
from collections import Counter
from datetime import datetime
from . import config as C, feeds, signals
from .broker import Account, write_json
from .feeds import IST

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "paper_data")


def cycle(acct, sess):
    acct.roll()
    try:
        vix = feeds.vix()
    except Exception:
        vix = None
    markets, candidates, frames = {}, [], {}
    for name, a in C.ASSETS.items():
        try:
            f = frames[name] = feeds.load(name, a)
            view, parts = signals.score(f)
        except Exception as e:
            markets[name] = dict(error=f"{type(e).__name__}: {e}"[:200], trade_name=a["trade_name"])
            acct.log("DATA_ERROR", asset=name, error=markets[name]["error"])
            sess["errors"] += 1
            continue
        total, blocked = signals.gates(a, f, view, parts, vix)
        markets[name] = dict(view, score=total, parts=parts, blocked=blocked, open=f["open"],
                             trade_name=a["trade_name"], trade_price=f["m1"][-1]["c"] if f["m1"] else None,
                             price_t=f["m1"][-1]["t"] if f["m1"] else None)
        if not blocked:
            candidates.append((total, name))
    p = acct.s["position"]
    if p:
        if p["asset"] in frames:
            acct.manage(C.ASSETS[p["asset"]], frames[p["asset"]]["m1"])
        else:
            acct.log("WARNING", asset=p["asset"], error="open position could not be checked: no data")
    for i, (total, name) in enumerate(sorted(candidates, reverse=True)):
        m = markets[name]
        if acct.s["seen"].get(name) == m["bar_t"]:
            m["blocked"].append("this bar was already evaluated")
            continue                                 # one decision per completed 15m bar
        why = acct.enter(name, C.ASSETS[name], m["trade_price"], signals.stop_pct(m), total, m["parts"])
        if why:
            m["blocked"].append(why)
        else:
            m["entered"] = True
            sess["entries"] += 1
    for name, m in markets.items():
        if "error" in m or acct.s["seen"].get(name) == m["bar_t"]:
            continue
        acct.s["seen"][name] = m["bar_t"]
        sess["evaluated"] += 1
        if not m.get("entered"):
            sess["filtered"] += 1
            sess["reasons"].update(r.split(" ")[0] if r.startswith("score") else r for r in m["blocked"])
            acct.log("FILTERED", asset=name, score=m["score"], price=m["price"], bar=m["bar_t"], reasons=m["blocked"])
    acct.mark()
    acct.save()
    sess["cycles"] += 1
    state = dict(updated=int(time.time()), mode=C.MODE, vix=vix, markets=markets, position=acct.s["position"],
                 stats=acct.stats(), trades=acct.s["trades"][-50:], equity=acct.s["equity"][-500:],
                 halted=[b for b in acct.breakers() if "already" not in b],
                 session={k: dict(v) if isinstance(v, Counter) else v for k, v in sess.items()},
                 rules=dict(min_score=C.MIN_SCORE, max_stop=C.MAX_STOP_PCT, risk=C.RISK_PER_TRADE,
                            max_alloc=C.MAX_ALLOCATION))
    write_json(os.path.join(DATA, "state.json"), state)
    return state


def report(state, sess):
    s, inr = state["stats"], lambda x: f"₹{x:,.2f}"
    ts = lambda t: datetime.fromtimestamp(t, IST).strftime("%d %b %Y %H:%M IST")
    mine = [t for t in state["trades"] if t["exit_t"] >= sess["started"]]
    L = [f"# Paper-trading session report", "", f"{ts(sess['started'])} to {ts(state['updated'])}. "
         "All trades and balances are simulated; prices are real.", "", "## Account", "", "| | |", "|---|---|",
         f"| Equity | {inr(s['equity'])} |", f"| Starting capital | {inr(s['start'])} |",
         f"| Total return | {s['total_return']:.2%} |", f"| Realized P&L | {inr(s['realized'])} |",
         f"| Unrealized P&L | {inr(s['unrealized'])} |",
         f"| Closed trades (all time) | {s['trades']} ({s['wins']} won, {s['losses']} lost) |",
         f"| Win rate | {'n/a, no closed trades' if s['win_rate'] is None else format(s['win_rate'], '.0%')} |",
         f"| Profit factor | {'n/a' if s['profit_factor'] is None else format(s['profit_factor'], '.2f')} |",
         f"| Max drawdown | {s['max_drawdown']:.2%} |", "", "## This session", "",
         f"- Cycles: {sess['cycles']}; signals evaluated: {sess['evaluated']}; entries: {sess['entries']}; "
         f"filtered: {sess['filtered']}; data errors: {sess['errors']}", ""]
    if mine:
        L += ["| Symbol | Entry | Exit | Reason | P&L |", "|---|---|---|---|---|"]
        L += [f"| {t['symbol']} | {t['entry']:.2f} | {t['exit']:.2f} | {t['reason']} | {inr(t['pnl'])} |" for t in mine]
    else:
        L.append("No trades closed.")
    p = state["position"]
    if p:
        L += ["", f"Open: {p['qty']} {p['symbol']} from {p['entry']:.2f}, stop {p['stop']:.2f}, target {p['target']:.2f}."]
    if sess["reasons"]:
        L += ["", "Why signals were filtered:", ""] + [f"- {r}: {n}" for r, n in sess["reasons"].most_common()]
    L += ["", "## Markets at session end", "", "| Asset | Price | Score | 1D / 1H / 15m | Blocked by |", "|---|---|---|---|---|"]
    for n, m in state["markets"].items():
        L.append(f"| {n} | n/a | n/a | n/a | {m['error']} |" if "error" in m else
                 f"| {n} | {m['last']:,.2f} | {m['score']} | {' / '.join(m['trends'].values())} | {'; '.join(m['blocked']) or 'entered'} |")
    os.makedirs(os.path.join(DATA, "reports"), exist_ok=True)
    path = os.path.join(DATA, "reports", datetime.fromtimestamp(sess["started"], IST).strftime("%Y-%m-%d_%H%M") + ".md")
    with open(path, "w") as fh:
        fh.write("\n".join(L) + "\n")
    return path


def main():
    ap = argparse.ArgumentParser(prog="paper_trader")
    ap.add_argument("cmd", choices=["once", "run", "serve"])
    ap.add_argument("--minutes", type=float, default=0, help="stop after N minutes (0 = until Ctrl-C)")
    ap.add_argument("--port", type=int, default=8000)
    o = ap.parse_args()
    if o.cmd == "serve":
        print(f"http://localhost:{o.port}/dashboard.html")
        h = functools.partial(http.server.SimpleHTTPRequestHandler, directory=ROOT)
        return http.server.ThreadingHTTPServer(("127.0.0.1", o.port), h).serve_forever()
    C.validate()
    acct = Account(DATA)
    sess = dict(started=int(time.time()), cycles=0, evaluated=0, filtered=0, entries=0, errors=0, reasons=Counter())
    state, end = None, time.time() + o.minutes * 60 if o.minutes else float("inf")
    try:
        while True:
            t = time.time()
            state = cycle(acct, sess)
            print(datetime.now(IST).strftime("%H:%M:%S"), f"equity {state['stats']['equity']:,.2f}", " | ".join(
                f"{n} {m.get('score', 'ERR')}{'*' if m.get('entered') else ''}" for n, m in state["markets"].items()), flush=True)
            nxt = t + C.CYCLE_S
            if o.cmd == "once" or nxt > end:
                break
            time.sleep(max(0, nxt - time.time()))
    except KeyboardInterrupt:
        pass
    if state:
        print("report:", report(state, sess))


if __name__ == "__main__":
    sys.exit(main())
