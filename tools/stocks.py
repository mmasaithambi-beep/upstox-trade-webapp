"""Individual shares: monthly momentum, including companies later delisted. python3 tools/stocks.py HISTORY_CACHE CASH_FOLDER

Each month the universe is the 200 most-traded shares of the previous 6 months (known at the time, so no survivorship).
Bonus/split days are detected from the opening price and adjusted. Trades at the next close; 0.25% per side.
A share that stops trading is written down by 50%, a deliberately harsh assumption.
Chosen on data to 2024; NIFTY and gold for 2025-26 were seen before, but no share-level result was.
"""
import csv, gzip, glob, itertools, os, sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date
import random
from statistics import mean, stdev, median
HOLD = "--holdout" in sys.argv
sys.argv = [a for a in sys.argv if a != "--holdout"]
CASHDIR = sys.argv[2]
sys.argv[2] = "-"
sys.argv.append("--holdout")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import opportunities as O

SIDE = 0.0025
FR = sorted({a / b for a, b in ((1, 2), (1, 3), (1, 4), (1, 5), (1, 10), (2, 3), (2, 5), (3, 5), (3, 4), (4, 5), (1, 20), (3, 10), (1, 6), (3, 8), (2, 15), (1, 8), (1, 7), (4, 7), (4, 9), (5, 8), (5, 9), (5, 7), (2, 7), (2, 9))})


G = {}


def read(p):
    r = {}
    for x in csv.reader(gzip.open(p, "rt")):
        try:
            c, o, t, hi, lo = float(x[5]), float(x[2]), float(x[7]), float(x[3]), float(x[4])
        except ValueError:
            continue
        if c > 0 and o > 0:
            r[x[0]] = (x[1], o, c, t, hi, lo)
    return os.path.basename(p)[:10], r


def load():
    end = "2027" if HOLD else "2025"
    fs = [f for f in sorted(glob.glob(CASHDIR + "/*.csv.gz")) if os.path.basename(f) < end]
    with ProcessPoolExecutor(4) as ex:
        raw = list(ex.map(read, fs, chunksize=40))
    days = [d for d, _ in raw]
    alias, names, S = {}, {}, defaultdict(dict)                      # ISIN joins a share across symbol changes
    adj, last, funds, G["adj"] = 0, {}, set(), {}
    for i, (d, r) in enumerate(raw):
        for sym, (isin, o, c, t, hi, lo) in r.items():
            k = (alias.get(isin) if isin else None) or names.get(sym)
            if k is None or (k != sym and i in S[k]):
                k = sym
            if isin:
                alias[isin] = k
            names[sym] = k
            if isin.startswith("INF"):                    # exchange-traded funds are not shares
                funds.add(k)
            h = S[k]
            j = last.get(k)
            f = 1.0
            if j is not None and i - j < 260:
                g = o / h[j][0]
                if g < 0.82:
                    q = min(FR, key=lambda z: abs(g / z - 1))
                    # shallow fractions (4:5 etc.) need a close match, or ordinary crashes pass as bonuses;
                    # opening on a clean fraction AND closing near it means a split/bonus, not a crash
                    if abs(g / q - 1) < 0.06 and abs(c / h[j][0] / q - 1) < (0.06 if q > 0.6 else 0.21):
                        f = q
                        adj += 1
                        G["adj"][k, i] = (h[j][0], o, c, q)
                f *= h[j][2]
            h[i] = (c, t, f)
            last[k] = i
            if "ohlc" in G:                               # full bars, for tools/swing.py
                G["ohlc"][k, i] = (o / f, hi / f, lo / f, c / f, t)
    # adjusted price = raw / cumulative factor
    A = {k: {i: (c / f, t) for i, (c, t, f) in h.items()} for k, h in S.items() if k not in funds}
    print("days", days[0], "to", days[-1], " shares ever listed", len(A), " split/bonus adjustments", adj)
    return days, A


def run(days, A, nif, look, hold, regime, off, start, end, side=SIDE, audit=None):
    ix = [i for i, d in enumerate(days) if start <= d < end]
    eq, w, pend, turn, last, rng = [1.0], {}, None, 0.0, {}, random.Random(f"{look}{off}")
    for n, i in enumerate(ix[1:], 1):
        val = {}
        for k, v in w.items():
            p = A[k].get(i)
            if p:
                val[k] = v * p[0] / last[k]
                if audit is not None:
                    audit.append((v * (p[0] / last[k] - 1), k, i))
                last[k] = p[0]
            elif i - max((j for j in range(i - 25, i) if j in A[k]), default=-99) > 20:
                val[k] = 0.0
                val["_"] = val.get("_", 0) + v * 0.5      # stopped trading: assume half is lost
            else:
                val[k] = v
        lost = val.pop("_", 0)
        g = sum(val.values()) + lost + (1 - sum(w.values())) * O.CASH
        e = eq[-1] * g
        w = {k: v / g for k, v in val.items() if v > 0}
        if pend is not None:
            pend = {k: v for k, v in pend.items() if i in A[k]}
            t = sum(abs(pend.get(k, 0) - w.get(k, 0)) for k in set(pend) | set(w))
            turn += t
            e *= 1 - t * side
            w, pend = dict(pend), None
            last = {k: A[k][i][0] for k in w}
        if (n - 1) % 21 == off:
            if regime and nif[i] < mean(nif[i - 199:i + 1]):
                pend = {}
            else:
                sc = {k: rng.random() if look.startswith("random") else v[look] for k, v in G["feat"][i].items()}
                best = sorted(sc, key=lambda k: -sc[k])
                keep = [k for k in w if k in best[:hold * 2]][:hold]     # keep a holding while it stays in the top 2N
                pend = {k: 1 / hold for k in (keep + [k for k in best if k not in keep])[:hold]}
        eq.append(e)
    return eq, turn


def features(i):
    """Signals for the 200 most-traded shares, using only prices up to day i."""
    A, out = G["A"], {}
    liq = sorted(((median(A[k][j][1] for j in range(i - 125, i + 1, 5) if j in A[k]), k) for k in A
                  if i in A[k] and i - 252 in A[k] and i - 126 in A[k] and i - 21 in A[k]
                  and sum(j in A[k] for j in range(i - 125, i + 1, 5)) >= 24), reverse=True)[:200]
    for _, k in liq:
        p = [A[k][j][0] for j in range(i - 252, i + 1, 3) if j in A[k]]
        if len(p) < 75:
            continue
        vol, b = stdev([b / a - 1 for a, b in zip(p, p[1:])]), A[k][i][0]
        y, h = b / A[k][i - 252][0] - 1, b / A[k][i - 126][0] - 1
        out[k] = {"12-1": A[k][i - 21][0] / A[k][i - 252][0] - 1, "6": h, "risk-adj": (y + h) / vol, "lowvol": -vol}
    return i, out


def prepare(starts, offs):
    need = set()
    for s in starts:
        ix = [i for i, d in enumerate(G["days"]) if d >= s]
        need |= {i for n, i in enumerate(ix[1:], 1) if (n - 1) % 21 in offs}
    with ProcessPoolExecutor(4) as ex:
        G["feat"] = dict(ex.map(features, sorted(need), chunksize=4))


def job(a):
    cfg, off, s, e, side = a
    eq, t = run(G["days"], G["A"], G["nif"], *cfg, off, s, e, side)
    return O.metrics(eq, O.yrs(s, min(e, G["days"][-1]))), t


def main():
    days, A = load()
    nd = {str(O.feeds.day(x["t"])): x["c"] for x in O.B.history(O.KEYS["NIFTY 50"], "days", 1, 3000, date(2005, 1, 1))}
    nif, z = [], None
    for d in days:
        z = nd.get(d, z)
        nif.append(z)
    G.update(days=days, A={k: v for k, v in A.items() if len(v) > 260 and max(t for _, t in v.values()) > 5e7}, nif=nif)
    if "--check" in sys.argv:                             # compare with Yahoo's split-adjusted closes
        for k in ("RELIANCE", "TCS", "INFY", "HDFCBANK", "BAJFINANCE", "EICHERMOT", "WIPRO", "KOTAKBANK", "SBIN", "ITC", "TITAN", "TRENT", "IRCTC", "ASHOKLEY", "BEL"):
            y = {str(O.feeds.day(x["t"])): x["c"] for x in O.feeds.yahoo(k + ".NS", "1d", "20y")}
            h = [(days[i], v[0]) for i, v in sorted(A.get(k, {}).items()) if days[i] in y]
            q = [(d, b / a / (y[d] / y[c]) - 1) for (c, a), (d, b) in zip(h, h[1:])]
            tot = h[-1][1] / h[0][1] / (y[h[-1][0]] / y[h[0][0]]) if h else 0
            print(f"  {k}: growth vs Yahoo {tot:.3f}  days off by over 3%:", [(d, round(e, 2)) for d, e in q if abs(e) > 0.03][:6])
        return
    print("shares with enough history and turnover:", len(G["A"]))
    s0, offs = "2011-04-01", (0, 7, 14)
    cfgs = list(itertools.product(("12-1", "6", "risk-adj", "lowvol"), (10, 20), (False, True)))

    def table(cs, s, e, side=SIDE):
        with ProcessPoolExecutor(4) as ex:
            r = list(ex.map(job, [(c, o, s, e, side) for c in cs for o in offs]))
        out = {}
        for i, c in enumerate(cs):
            m = [x[0] for x in r[i * 3:i * 3 + 3]]
            out[c] = {k: mean(x[k] for x in m) for k in m[0]} | dict(lo=min(x["cagr"] for x in m), hi=max(x["cagr"] for x in m), t=mean(x[1] for x in r[i * 3:i * 3 + 3]) / O.yrs(s, min(e, days[-1])))
        return out
    prepare(("2025-01-01", "2026-01-01") if HOLD else (s0, "2018-01-01"), offs)
    fmt = lambda m: f"range {m['lo']:.1%}..{m['hi']:.1%}  turnover {m['t']:.1f}x/yr"
    if not HOLD:
        t = table(cfgs, s0, "2025-01-01")
        print("\nApr 2011 - 2024 after costs (signal, shares held, cash when NIFTY under 200-day average)")
        for c in sorted(cfgs, key=lambda c: -t[c]["sharpe"]):
            O.show(str(c), t[c], fmt(t[c]))
        b = max(cfgs, key=lambda c: t[c]["sharpe"])
        print("CHOSEN", b)
        for s, e in ((s0, "2018-01-01"), ("2018-01-01", "2025-01-01")):
            O.show(f"  {s[:4]}-{e[:4]}", table([b], s, e)[b])
        O.show("  double costs", table([b], s0, "2025-01-01", 2 * SIDE)[b])
        rnd = table([(f"random{j}", 10, False) for j in range(12)], s0, "2025-01-01")
        v = sorted(m["cagr"] for m in rnd.values())
        print(f"  10 shares picked at random from the same 200, 36 runs: average {mean(v):.1%} per year, best group {v[-1]:.1%}")
        au = []
        eq, _ = run(days, G["A"], nif, *b, 0, s0, "2025-01-01", SIDE, au)
        fx = [(a, k, days[i], G["adj"][k, i]) for a, k, i in au if (k, i) in G["adj"]]
        print(f"  splits/bonuses while held: {len(fx)}, total effect {sum(x[0] for x in fx):+.1%}; largest:", [(k, d, f"{a:+.1%}", z[0], z[2], round(z[3], 3)) for a, k, d, z in sorted(fx, key=lambda x: -abs(x[0]))[:8]])
        print("  biggest days:", [(k, days[i], f"{a:+.1%}") for a, k, i in sorted(au, key=lambda x: -abs(x[0]))[:12]])
        by = defaultdict(float)
        for a, k, i in au:
            by[k] += a
        print("  shares used", len(by), " top contributors:", [(k, f"{v:+.0%}") for k, v in sorted(by.items(), key=lambda x: -x[1])[:8]], " sum", f"{sum(by.values()):.0%}")
        d2 = [d for d in days if d >= s0]
        print("  by year:", " ".join(f"{y}:{[e for d, e in zip(d2, eq) if d[:4] == str(y)][-1] / ([e for d, e in zip(d2, eq) if d[:4] < str(y)] or [1])[-1] - 1:+.0%}" for y in range(2011, 2025)))
        O.show("  hold NIFTY 50", O.metrics([p for d, p in zip(days, nif) if s0 <= d], O.yrs(s0, days[-1])))
    else:
        look, h, reg = sys.argv[2], int(sys.argv[3]), sys.argv[4] == "True"  # (one argument was consumed on import)
        for s, e in (("2025-01-01", "2027-01-01"), ("2025-01-01", "2026-01-01"), ("2026-01-01", "2027-01-01")):
            m = table([(look, h, reg)], s, e)[(look, h, reg)]
            O.show(f"UNSEEN {s[:4]}-{min(e, days[-1])[:7]} {(look, h, reg)}", m, fmt(m))
        O.show("  double costs, 2025 on", table([(look, h, reg)], "2025-01-01", "2027-01-01", 2 * SIDE)[(look, h, reg)])
        O.show("  hold NIFTY 50", O.metrics([p for d, p in zip(days, nif) if "2025" <= d], O.yrs("2025-01-01", days[-1])))


if __name__ == "__main__":
    main()
