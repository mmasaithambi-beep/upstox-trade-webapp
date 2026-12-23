"""Backtest the live rules, untuned, on real 15-minute candles: python3 tools/backtest.py [cache_folder]

Uses the live scoring, gates, sizing, costs and exits. Signals use completed bars only; entries fill at the next
bar's open plus slippage. Differences from live, all because the history does not exist:
  - no past option chains or order books, so those categories score 0 (maximum possible 80, against 95 live)
  - no past futures volume and indices have none, so ETF volume is used for the volume score ONLY;
    every signal, entry, exit and profit is at index prices
  - exits are checked on 15-minute bars (stop assumed first if a bar touches both)
LINK 15-minute history covers under 60 days, so it is tested separately.
"""
import json, os, random, sys, tempfile, urllib.parse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import date, timedelta
from statistics import mean, median
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paper_trader import config as C, feeds, signals
from paper_trader.broker import Account

CACHE = sys.argv[1] if len(sys.argv) > 1 else os.path.join(tempfile.gettempdir(), "paper_trader_history")
START = date(2022, 1, 1)
VOLUME_PROXY = {"NIFTY 50": "NSE_EQ|INF204KB14I2", "SENSEX": "NSE_EQ|INF346A01034", "BANK NIFTY": "NSE_EQ|INF204KB15I9"}
INDICES = [n for n, a in C.ASSETS.items() if a["exch"]]


def history(key, unit, n, chunk, start=START):
    path = os.path.join(CACHE, f"{key}_{unit}{n}_{start}_{feeds.day()}.json".replace("|", "_").replace(" ", "_"))
    if os.path.exists(path):
        return json.load(open(path))
    spans, e = [], feeds.day()
    while e > start:
        s = max(start, e - timedelta(days=chunk))
        spans.append((e, s))
        e = s
    k = urllib.parse.quote(key, safe="")
    get = lambda x: feeds._bars(feeds._get(f"{feeds.UPSTOX}/v3/historical-candle/{k}/{unit}/{n}/{x[0]}/{x[1]}")["data"]["candles"])
    with ThreadPoolExecutor(4) as ex:
        out = {b["t"]: b for bars in ex.map(get, spans) for b in bars}
    out = [out[t] for t in sorted(out)]
    json.dump(out, open(path, "w"))
    return out


def regular(bars):
    return [b for b in bars if 33300 <= (b["t"] + 19800) % 86400 < 55800]


def load(name):
    a = C.ASSETS[name]
    if name == "LINK":
        d, h, m = [feeds.yahoo(a["yahoo"], i, r) for i, r in (("1d", "2y"), ("1h", "6mo"), ("15m", "60d"))]
        return d, h, m, m, d, []
    old = date(2021, 1, 1)
    return (history(a["index"], "days", 1, 3000, old), regular(history(a["index"], "hours", 1, 80)),
            regular(history(a["index"], "minutes", 15, 28)), regular(history(VOLUME_PROXY[name], "minutes", 15, 28)),
            None, history("NSE_INDEX|India VIX", "days", 1, 3000, old))


def evaluate(name):
    """Every bar scored by the live code. Returns candidates: (time, asset, score, vetoes other than score, stop)."""
    a = C.ASSETS[name]
    d, h, m, tr, td, vx = load(name)
    C.MIN_SCORE = -1                                  # threshold is applied later, in simulate()
    dd, dh, dt, dv = [feeds.day(b["t"]) for b in d], [b["t"] for b in h], [b["t"] for b in tr], [feeds.day(b["t"]) for b in vx]
    ddt = [feeds.day(b["t"]) for b in td or []]
    out, dist, n = [], Counter(), 0
    for i in range(200, len(m)):
        now, today = m[i]["t"] + 900, feeds.day(m[i]["t"])
        k, j, q = bisect_left(dd, today), bisect_right(dh, now - 3600), bisect_right(dt, m[i]["t"])
        if k < 200 or j < 200 or (name == "LINK" and q < 30):
            continue
        kt = bisect_left(ddt, today)
        turn = [b["v"] for b in td[max(0, kt - 20):kt]] if td else None
        kv = bisect_left(dv, today)                   # yesterday's VIX close: no look-ahead
        f = dict(d=d[max(0, k - 250):k], h1=h[max(0, j - 300):j], m15=m[i - 199:i + 1], m1=[dict(m[i], t=now - 30)],
                 open=True, close=(now + 19800) // 86400 * 86400 - 19800 + 55800 if a["exch"] else None,
                 vol=tr[max(0, q - 300):q] if a["exch"] else td[max(0, k - 25):k], vol_kind="15m" if a["exch"] else "daily",
                 turnover=median(turn or [0]) if td else None, chain=None)
        if a["exch"] and (not q or tr[q - 1]["t"] != m[i]["t"]):
            f["vol"] = None                           # ETF did not trade in this bar
        v, p = signals.score(f)
        total, g = signals.gates(a, f, v, p, vx[kv - 1]["c"] if kv else None, now)
        n += 1
        dist[total // 10 * 10] += 1
        if total > 50:
            out.append((now, name, total, g, signals.stop_pct(v)))
    return name, out, dict(sorted(dist.items())), n, m[-n]["t"]


def simulate(cands, bars, threshold, costs=True):
    assets = C.ASSETS if costs else {n: dict(a, cost=dict(pct=0, flat=0, slip=0)) for n, a in C.ASSETS.items()}
    acct = Account(tempfile.mkdtemp())
    acct.log = lambda *a, **k: None
    at = {n: {b["t"]: b for b in x} for n, x in bars.items()}
    by, blocked, halted = defaultdict(list), Counter(), None
    for c in cands:
        by[c[0]].append(c)
    for now in sorted({b["t"] for x in bars.values() for b in x} | set(by)):
        acct.roll(now)
        # Decisions at `now` come first (they use bars that ended at `now`), then the bar starting at `now` plays out.
        for _, name, total, g, stop in sorted(by.get(now, []), key=lambda c: -c[2]):
            if total <= threshold:
                continue
            nxt = at[name].get(now)
            why = g or ([] if nxt else ["no next bar to fill in"]) or [x for x in [acct.enter(
                name, assets[name], nxt["o"], stop, total, {}, now)] if x]
            blocked.update(x.split(" (")[0].split(" is ")[0] for x in why)
        p = acct.s["position"]
        b = at[p["asset"]].get(now) if p else None
        if b:
            acct.manage(assets[p["asset"]], [b], now + 900)
        acct.mark(now + 900)
        if not halted and any("halted" in x for x in acct.breakers(now)):
            halted = str(feeds.day(now))
    return acct, blocked, halted


def summary(label, acct, blocked, halted):
    s, t = acct.stats(), acct.s["trades"]
    r = [x["pnl_pct"] for x in t]
    print(f"\n### {label}\ntrades {s['trades']}  wins {s['wins']}  win rate {s['win_rate'] or 0:.0%}  return {s['total_return']:.2%}  "
          f"max drawdown {s['max_drawdown']:.2%}  profit factor {s['profit_factor'] or 0:.2f}  fees {sum(x['fees'] for x in t):,.0f}  halted {halted}")
    if t:
        rnd = random.Random(1)
        boot = sorted(mean(rnd.choices(r, k=len(r))) for _ in range(5000))
        gross = sum(x["pnl"] + x["fees"] for x in t)
        print(f"mean trade {mean(r):.3%} of position (95% interval {boot[125]:.3%} to {boot[4875]:.3%})  P&L before fees {gross:,.0f}")
        for key, fn in (("exits", lambda x: x["reason"]), ("asset", lambda x: x["asset"]), ("year", lambda x: str(feeds.day(x["exit_t"]).year))):
            g = defaultdict(list)
            for x in t:
                g[fn(x)].append(x["pnl"])
            print(f"  {key}: " + "; ".join(f"{k} n={len(v)} wins={sum(y > 0 for y in v)} pnl={sum(v):,.0f}" for k, v in sorted(g.items())))
        print(f"  worst trade {min(r):.2%} of position; best {max(r):.2%}")
    print("  blocked:", dict(blocked.most_common(8)))


def main():
    os.makedirs(CACHE, exist_ok=True)
    for n in INDICES:                                 # download serially to respect the rate limit
        load(n)
    with ProcessPoolExecutor(4) as ex:
        res = {r[0]: r for r in ex.map(evaluate, C.ASSETS)}
    for name, _, dist, n, t0 in res.values():
        print(name, "from", feeds.day(t0), "bars", n, "scores", dist)
    bars = {n: load(n)[2] for n in C.ASSETS}
    idx = sorted((c for n in INDICES for c in res[n][1]), key=lambda c: c[0])
    t0 = min(res[n][4] for n in INDICES)
    ib = {n: [b for b in bars[n] if b["t"] >= t0] for n in INDICES}
    # 59 is 70 scaled from the 95 points available live to the 80 available here.
    for thr in (70, 59):
        for costs in (True, False):
            tag = f"score > {thr}, {'after' if costs else 'before'} costs"
            summary(f"All three indices, one account, {tag}", *simulate(idx, ib, thr, costs))
            for n in INDICES:
                summary(f"{n} alone, {tag}", *simulate(res[n][1], {n: ib[n]}, thr, costs))
    for thr in (70, 59):
        summary(f"LINK only, score > {thr}", *simulate(res["LINK"][1], {"LINK": [b for b in bars["LINK"] if b["t"] >= res["LINK"][4]]}, thr))
    for n, b in ib.items():
        print(f"\nBuy and hold {n} index, {feeds.day(b[0]['t'])} to {feeds.day(b[-1]['t'])}: {b[-1]['c'] / b[0]['o'] - 1:.2%} before costs")


if __name__ == "__main__":
    main()
