"""Strategy search on daily index bars, 2006-2024: python3 tools/research.py CACHE
Final check of the ONE chosen strategy on 2025 onward:   python3 tools/research.py CACHE --holdout

Rules fixed before looking at any result:
  - long only, one position, stop never wider than 5%, live cost assumptions, signal at close, fill at next open
  - pick the configuration with the best Sharpe averaged with its grid neighbours (so a lucky spike cannot win),
    needing 30+ trades and a positive Sharpe in both halves (2006-2014, 2015-2024)
Amended before the holdout was opened: momentum's top score depended on which day it re-ranked (Sharpe 0.34-0.72 over
the 20 possible days, mean 0.51), so it is judged on that mean. That leaves trend [200, 0.01] as the choice.
"""
import itertools, math, os, sys
from collections import defaultdict
from datetime import date
from statistics import mean, stdev
HOLD = "--holdout" in sys.argv
sys.argv = [a for a in sys.argv if a != "--holdout"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest as B
from paper_trader import config as C, feeds

COST, SLIP, FLAT = 0.0002, 0.0005, 20.0
NAMES = B.INDICES
CHOSEN = ("trend", dict(n=200, buf=0.01))
# family -> parameter grid. trend: hold while above SMA(n) with a buffer. breakout: N-day high, exit on M-day low.
# pullback: above SMA200 and RSI2 oversold, exit on strength. momentum: strongest index, re-ranked every k days.
GRID = {
    "trend": dict(n=[50, 100, 150, 200], buf=[0.0, 0.01, 0.02]),
    "breakout": dict(n=[20, 50, 100], m=[10, 20, 50]),
    "pullback": dict(lo=[5, 10, 15], up=[5, 10], hold=[5, 10]),
    "momentum": dict(look=[60, 120, 250], k=[5, 20], sma=[100, 200]),
}


def data():
    out = {}
    for n in NAMES:
        b = [x for x in B.history(C.ASSETS[n]["index"], "days", 1, 3000, date(2000, 1, 1)) if x["h"] > x["l"]]
        out[n] = {str(feeds.day(x["t"])): x for x in b}
    days = sorted(set.intersection(*[set(v) for v in out.values()]))
    days = [d for d in days if d >= "2005-01-01" and (HOLD or d < "2025")]
    return days, {n: [out[n][d] for d in days] for n in NAMES}


def sma(c, n):
    s, out = 0.0, []
    for i, x in enumerate(c):
        s += x - (c[i - n] if i >= n else 0)
        out.append(s / n if i >= n - 1 else None)
    return out


def rsi2(c):
    out, u, d = [50.0], 0.0, 0.0
    for a, b in zip(c, c[1:]):
        u, d = (u + max(b - a, 0)) / 2, (d + max(a - b, 0)) / 2
        out.append(100 * u / (u + d) if u + d else 50.0)
    return out


def signals(fam, p, bars):
    """Per index: enter[i], leave[i], rank[i], all known at the close of day i."""
    S = {}
    for n, b in bars.items():
        c, N = [x["c"] for x in b], len(b)
        if fam == "trend":
            m = sma(c, p["n"])
            e = [bool(m[i] and c[i] > m[i] * (1 + p["buf"])) for i in range(N)]
            x = [bool(m[i] and c[i] < m[i] * (1 - p["buf"])) for i in range(N)]
            r = [c[i] / m[i] if m[i] else 0 for i in range(N)]
        elif fam == "breakout":
            e = [i >= p["n"] and c[i] > max(y["h"] for y in b[i - p["n"]:i]) for i in range(N)]
            x = [i >= p["m"] and c[i] < min(y["l"] for y in b[i - p["m"]:i]) for i in range(N)]
            r = [c[i] / c[max(0, i - 60)] for i in range(N)]
        elif fam == "pullback":
            m, q, u = sma(c, 200), rsi2(c), sma(c, p["up"])
            e = [bool(m[i] and c[i] > m[i] and q[i] < p["lo"]) for i in range(N)]
            x = [bool(u[i] and c[i] > u[i]) for i in range(N)]
            r = [-v for v in q]
        else:
            m, L = sma(c, p["sma"]), p["look"]
            r = [c[i] / c[i - L] if i >= L else 0 for i in range(N)]
            e = [bool(m[i] and c[i] > m[i] and r[i] > 1) for i in range(N)]
            x = [False] * N
        S[n] = (e, x, r)
    if fam == "momentum":                                 # leave only on a rebalance day, if weak or no longer best
        for i in range(len(next(iter(bars.values())))):
            best = max(NAMES, key=lambda n: S[n][2][i])
            for n in NAMES:
                if i % p["k"] == p.get("phase", 0):
                    S[n][1][i] = not S[n][0][i] or n != best
                S[n][0][i] = S[n][0][i] and n == best and i % p["k"] == p.get("phase", 0)
    return S


def run(fam, p, days, bars, start, end, stop=0.045, alloc=1.0, cap=100_000.0):
    """Returns (daily equity list, trades). Entries are capped so stop + slippage stays under 5%."""
    S = signals(fam, p, bars)
    cash, pos, eq, trades = cap, None, [], []

    def sell(px, i, why):
        nonlocal cash, pos
        f = px * (1 - SLIP)
        fee = pos["q"] * f * COST + FLAT
        cash += pos["q"] * f - fee
        pnl = pos["q"] * (f - pos["e"]) - fee - pos["fee"]
        trades.append(dict(asset=pos["n"], d0=pos["d"], d1=days[i], ret=pnl / (pos["q"] * pos["e"]), pnl=pnl, why=why))
        pos = None
    for i in range(1, len(days)):
        if not start <= days[i] < end:
            continue
        j = i - 1                                         # yesterday's close decides today's open
        if pos:
            e, x, _ = S[pos["n"]]
            if x[j] or (fam == "pullback" and i - pos["i"] >= p["hold"]):
                sell(bars[pos["n"]][i]["o"], i, "signal")
        if not pos:
            can = [n for n in NAMES if S[n][0][j]]
            if can:
                n = max(can, key=lambda n: S[n][2][j])
                f = bars[n][i]["o"] * (1 + SLIP)
                q = (cash * alloc - FLAT) / (f * (1 + COST))
                fee = q * f * COST + FLAT
                cash -= q * f + fee
                pos = dict(n=n, e=f, q=q, fee=fee, i=i, d=days[i], stop=f * (1 - stop))
        if pos:
            b = bars[pos["n"]][i]
            if b["l"] <= pos["stop"]:
                sell(min(pos["stop"], b["o"]), i, "stop")
        eq.append(cash + (pos["q"] * bars[pos["n"]][i]["c"] if pos else 0))
    if pos:
        last = max(i for i in range(len(days)) if days[i] < end)
        sell(bars[pos["n"]][last]["c"], last, "period end")
        eq[-1] = cash
    return eq, trades


def stats(eq, trades, cap=100_000.0):
    r = [b / a - 1 for a, b in zip([cap] + eq, eq)]
    peak, dd = cap, 0.0
    for x in eq:
        peak = max(peak, x)
        dd = max(dd, 1 - x / peak)
    w = [t["pnl"] for t in trades if t["pnl"] > 0]
    l = [-t["pnl"] for t in trades if t["pnl"] <= 0]
    return dict(sharpe=mean(r) / stdev(r) * math.sqrt(250) if stdev(r) else 0, cagr=(eq[-1] / cap) ** (250 / len(eq)) - 1,
                ret=eq[-1] / cap - 1, dd=dd, n=len(trades), win=len(w) / len(trades) if trades else 0,
                pf=sum(w) / sum(l) if sum(l) else 0, avg=mean(t["ret"] for t in trades) if trades else 0)


def show(tag, s):
    print(f"{tag:46s} sharpe {s['sharpe']:5.2f}  cagr {s['cagr']:6.1%}  total {s['ret']:7.1%}  maxDD {s['dd']:5.1%}  "
          f"trades {s['n']:4d}  win {s['win']:4.0%}  PF {s['pf']:.2f}  avg {s['avg']:.2%}")


def hold(n, days, bars, start, end):
    c = [b["c"] for d, b in zip(days, bars[n]) if start <= d < end]
    o = next(b["o"] for d, b in zip(days, bars[n]) if d >= start)
    return stats([100_000 * x / o for x in c], [])


def search(days, bars):
    rows = []
    for fam, g in GRID.items():
        keys, res = list(g), {}
        for ix in itertools.product(*[range(len(v)) for v in g.values()]):
            p = {k: g[k][i] for k, i in zip(keys, ix)}
            full, a, b = [stats(*run(fam, p, days, bars, s, e)) for s, e in
                          (("2006", "2025"), ("2006", "2015"), ("2015", "2025"))]
            res[ix] = (p, full, a, b)
        for ix, (p, full, a, b) in res.items():
            near = [r[1]["sharpe"] for jx, r in res.items() if sum(abs(u - v) for u, v in zip(ix, jx)) <= 1]
            rows.append((mean(near), fam, p, full, a, b))
    return sorted(rows, key=lambda r: -r[0])


if __name__ == "__main__":
    days, bars = data()
    print("data", days[0], "to", days[-1])
    if not HOLD:
        rows = search(days, bars)
        print(len(rows), "configurations; top 15 by neighbour-averaged Sharpe, then best per family\n")
        seen = set()
        for i, (s, fam, p, full, a, b) in enumerate(rows):
            ok = full["n"] >= 30 and a["sharpe"] > 0 and b["sharpe"] > 0
            if i < 15 or fam not in seen:
                show(f"{'ok ' if ok else 'NO '}{s:.2f} {fam} {list(p.values())}", full)
                print(f"{'':12s}halves: sharpe {a['sharpe']:.2f} / {b['sharpe']:.2f}   cagr {a['cagr']:.1%} / {b['cagr']:.1%}")
            seen.add(fam)
        phases = [stats(*run("momentum", dict(look=60, k=20, sma=100, phase=f), days, bars, "2006", "2025"))["sharpe"] for f in range(20)]
        print(f"\nmomentum [60, 20, 100] over all 20 re-rank days: sharpe mean {mean(phases):.2f}, {min(phases):.2f} to {max(phases):.2f}")
    periods = [("2006", "2025")] + ([("2025", "2027")] if HOLD else [])
    for s, e in periods:
        print(f"\n=== chosen {CHOSEN}, {max(s, days[0])} to {[d for d in days if d < e][-1]} ===")
        for al in (1.0, 0.5, 0.21):                       # 0.21 is what 1% risk with a 4.5% stop allows
            eq, tr = run(*CHOSEN, days, bars, s, e, alloc=al)
            show(f"all three, {al:.0%} of account per trade", stats(eq, tr))
        allnames = list(NAMES)
        for n in allnames:
            NAMES[:] = [n]
            show(n + " alone, 100%", stats(*run(*CHOSEN, days, {n: bars[n]}, s, e)))
        NAMES[:] = allnames
        for n in NAMES:
            show("buy and hold " + n, hold(n, days, bars, s, e))
        if s == "2025":
            for t in run(*CHOSEN, days, bars, s, e)[1]:
                print("  ", t["asset"], t["d0"], t["d1"], f"{t['ret']:.2%}", t["why"])
