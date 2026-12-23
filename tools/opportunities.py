"""Two opportunities that do not need to forecast NIFTY: python3 tools/opportunities.py HISTORY_CACHE FO_FOLDER [--holdout]

A. Monthly rotation (spot only) between NIFTY 50, Next 50, Midcap 100, Bank, gold and cash, by past return.
B. Selling NIFTY monthly option spreads with a fixed maximum loss (breaks the spot-only rule; research only).

Rules fixed before looking at results: choose each family's best configuration on data to 2024 by Sharpe above cash,
then test it once on 2025 onward. Rotation is averaged over 7 rebalance days so a lucky day cannot win.
Idle money earns 6% a year. Index returns exclude dividends (about 1.2% a year). Income tax is not modelled.
"""
import csv, gzip, itertools, math, os, pickle, sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from statistics import mean, stdev
HOLD = "--holdout" in sys.argv
sys.argv = [a for a in sys.argv if a != "--holdout"]
FO = sys.argv.pop(2)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest as B
from paper_trader import feeds

CASH = 1.06 ** (1 / 247)
SIDE = 0.0007                                             # fee + slippage per side, as in the live engine
KEYS = {"NIFTY 50": "NSE_INDEX|Nifty 50", "NEXT 50": "NSE_INDEX|Nifty Next 50", "MIDCAP 100": "NSE_INDEX|NIFTY MIDCAP 100",
        "BANK NIFTY": "NSE_INDEX|Nifty Bank", "GOLD": "NSE_EQ|INF204KB17I5"}
LOOKS = {"6m": [126], "12m": [250], "3+6+12m": [63, 126, 250]}
END = "2027" if HOLD else "2025"


def closes():
    P = {n: {str(feeds.day(x["t"])): x["c"] for x in B.history(k, "days", 1, 3000, date(2005, 1, 1)) if x["c"] > 0} for n, k in KEYS.items()}
    # Upstox has no gold prices for 2011-2014; Yahoo's match it elsewhere, so they fill the hole.
    for x in feeds.yahoo("GOLDBEES.NS", "1d", "20y"):
        P["GOLD"].setdefault(str(feeds.day(x["t"])), x["c"])
    days = [d for d in sorted(set.intersection(*[set(v) for v in P.values()])) if d < END]
    gaps = [(a, b) for a, b in zip(days, days[1:]) if (date.fromisoformat(b) - date.fromisoformat(a)).days > 15]
    assert not gaps, f"hole in price history: {gaps}"
    out = {n: [v[d] for d in days] for n, v in P.items()}
    jump = [(n, d) for n, v in out.items() for a, b, d in zip(v, v[1:], days[1:]) if not 0.75 < b / a < 1.25]
    assert not jump, f"bad price: {jump}"
    return days, out


def metrics(eq, years):
    r = [b / a - 1 for a, b in zip(eq, eq[1:])]
    x = [a - (CASH - 1) for a in r]
    pk = dd = 0
    for e in eq:
        pk = max(pk, e)
        dd = max(dd, 1 - e / pk)
    return dict(cagr=(eq[-1] / eq[0]) ** (1 / years) - 1, total=eq[-1] / eq[0] - 1, dd=dd, sharpe=mean(x) / stdev(x) * math.sqrt(len(r) / years) if stdev(x) else 0)


def show(tag, m, extra=""):
    print(f"{tag:52s} per year {m['cagr']:6.1%}  total {m['total']:7.1%}  maxDD {m['dd']:5.1%}  sharpe over cash {m['sharpe']:5.2f}  {extra}")


def yrs(a, b):
    return (date.fromisoformat(b) - date.fromisoformat(a)).days / 365.25


# ---------- A. rotation ----------
def rotate(days, P, look, top, absf, off, start, end, stop=None):
    """Decide at a close, trade at the next close. Optional stop: leave for cash until the next rebalance."""
    names, eq, w, pend, sw, ent = list(P), [1.0], {}, None, 0, {}
    ix = [i for i, d in enumerate(days) if start <= d < end]
    for n, i in enumerate(ix[1:], 1):
        g = CASH
        if w:
            g = sum(v * P[k][i] / P[k][i - 1] for k, v in w.items()) + (1 - sum(w.values())) * CASH
            w = {k: v * P[k][i] / P[k][i - 1] / g for k, v in w.items()}
        e = eq[-1] * g
        if pend is not None:
            turn = sum(abs(pend.get(k, 0) - w.get(k, 0)) for k in set(pend) | set(w))
            if turn > 0.05:
                e *= 1 - turn * SIDE
                sw += 1
                ent = {k: ent.get(k, P[k][i]) if k in w else P[k][i] for k in pend}
                w = dict(pend)
            pend = None
        if stop and w:
            keep = {k: v for k, v in w.items() if P[k][i] > ent[k] * (1 - stop)}
            if len(keep) < len(w):
                pend = keep
        if (n - 1) % 21 == off:
            sc = {k: mean(P[k][i] / P[k][i - l] - 1.06 ** (l / 247) for l in LOOKS[look]) for k in names}
            pick = sorted(names, key=lambda k: -sc[k])[:top]
            pend = {k: 1 / top for k in pick if sc[k] > 0 or not absf}
        eq.append(e)
    return eq, sw


def rot_stats(days, P, cfg, start, end, stop=None):
    y = yrs(start, min(end, days[-1]))
    v = [rotate(days, P, *cfg, o, start, end, stop) for o in range(0, 21, 3)]
    m = [metrics(e, y) for e, _ in v]
    r = {k: mean(x[k] for x in m) for k in m[0]}
    r["lo"], r["hi"], r["sw"], r["worstdd"] = min(x["cagr"] for x in m), max(x["cagr"] for x in m), mean(s for _, s in v) / y, max(x["dd"] for x in m)
    return r


# ---------- B. option spreads ----------
def load_day(d):
    q = {}
    try:
        for x in csv.reader(gzip.open(os.path.join(FO, f"{d}.csv.gz"), "rt")):
            if x[0] == "NIFTY" and x[1] != "F":
                px = float(x[7]) if float(x[9]) > 0 else float(x[8])
                q[(x[2], x[1], float(x[3]))] = (px, float(x[9]))
    except FileNotFoundError:
        return d, None
    m = defaultdict(list)                                 # keep this and next month's monthly expiries
    for e in {k[0] for k in q}:
        m[e[:7]].append(e)
    keep = {max(m[k]) for k in sorted(m)[:3]}
    return d, {k: v for k, v in q.items() if k[0] in keep}


def chain_data(days):
    path = os.path.join(B.CACHE, f"monthly_{END}.pkl")
    if os.path.exists(path):
        return pickle.load(open(path, "rb"))
    with ProcessPoolExecutor(4) as ex:
        r = {d: q for d, q in ex.map(load_day, days, chunksize=20) if q}
    pickle.dump(r, open(path, "wb"))
    return r


N = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))


def delta(px, f, k, t, call):
    lo, hi = 0.01, 3.0
    for _ in range(40):
        v = (lo + hi) / 2
        d1 = (math.log(f / k) + v * v * t / 2) / (v * math.sqrt(t))
        d2 = d1 - v * math.sqrt(t)
        p = f * N(d1) - k * N(d2) if call else k * N(-d2) - f * N(-d1)
        lo, hi = (v, hi) if p < px else (lo, v)
    return N(d1) if call else 1 - N(d1)


def spreads(days, spot, Q, struct, dl, wing, tp, start, end, risk=0.05, slip=0.015):
    """Enter the day after each monthly expiry; hold to expiry, or exit once `tp` of the credit is earned."""
    dd = [d for d in days if start <= d < end and d in Q]
    eq, pos, log, cash = [1.0], None, [], 1.0
    val = lambda q, legs: sum(s * q[l][0] for l, s in legs)
    # Per leg and side: slippage of 1.5% of premium or 0.5 point, plus taxes/charges of about 0.15% of premium.
    fee = lambda q, legs: sum(max(slip * q[l][0], 0.5) + 0.0015 * q[l][0] for l, _ in legs)
    for a, d in zip(dd, dd[1:]):
        cash *= CASH
        q, S = Q[d], spot[d]
        if pos:
            legs, x = pos["legs"], pos["x"]
            if d >= x:
                v = sum(s * max(0, (S - l[2]) if l[1] == "CE" else (l[2] - S)) for l, s in legs)
                c = 0.0
            elif all(l in q for l, _ in legs):
                v, c = val(q, legs), 0.0
                if tp and pos["cr"] + v >= tp * pos["cr"]:
                    c = fee(q, legs)
                    x = d
            else:
                v, c = pos["v"], 0.0
            pos["v"] = v
            if d >= x:
                pnl = (pos["cr"] + v - c - pos["fee"]) * pos["n"]
                cash += pnl
                log.append((pos["d"], d, pnl / pos["base"]))
                pos = None
        if not pos:
            m = sorted({k[0] for k in q if k[0] > d})
            exp = next((e for e in m if (date.fromisoformat(e) - date.fromisoformat(d)).days >= 20), None)
            if exp and (date.fromisoformat(exp) - date.fromisoformat(d)).days <= 40:
                t = (date.fromisoformat(exp) - date.fromisoformat(d)).days / 365
                K = {s: {k[2]: v[0] for k, v in q.items() if k[0] == exp and k[1] == s and v[1] > 0 and v[0] > 0.5} for s in ("CE", "PE")}
                both = set(K["CE"]) & set(K["PE"])
                if len(both) > 5:
                    at = min(both, key=lambda k: abs(k - S))
                    f, legs = at + K["CE"][at] - K["PE"][at], []
                    for s in (["PE", "CE"] if struct == "condor" else ["PE"]):
                        o = {k: abs(delta(p, f, k, t, s == "CE")) for k, p in K[s].items() if (k > f if s == "CE" else k < f)}
                        if not o:
                            break
                        sh = min(o, key=lambda k: abs(o[k] - dl))
                        far = [k for k in K[s] if (k > sh if s == "CE" else k < sh)]
                        if not far:
                            break
                        lg = min(far, key=lambda k: abs(abs(k - sh) - wing * S))
                        if abs(o[sh] - dl) > 0.08 or abs(abs(lg - sh) - wing * S) > 0.015 * S:
                            break
                        legs += [((exp, s, sh), -1), ((exp, s, lg), 1)]
                    else:
                        cr = -val(q, legs)
                        w = max(abs(legs[i][0][2] - legs[i + 1][0][2]) for i in range(0, len(legs), 2))
                        if cr > 0:
                            fe = fee(q, legs)
                            pos = dict(legs=legs, x=exp, cr=cr, v=-cr, fee=fe, n=cash * risk / (w - cr + fe), base=cash, d=d)
        eq.append(cash + (pos["n"] * (pos["cr"] + pos["v"] - pos["fee"]) if pos else 0))
    m = metrics(eq, yrs(dd[0], dd[-1]))
    r = [x[2] for x in log]
    m.update(n=len(r), win=sum(x > 0 for x in r) / max(1, len(r)), worst=min(r, default=0), avg=mean(r) if r else 0)
    return m, log


def main():
    days, P = closes()
    print("rotation data", days[0], "to", days[-1])
    A0, B0 = "2008-04-01", "2012-03-01"
    Q = chain_data([d for d in days if d >= B0])
    spot = dict(zip(days, P["NIFTY 50"]))
    fmt = lambda m: f"range {m['lo']:.1%}..{m['hi']:.1%}  worst DD {m['worstdd']:.0%}  trades/yr {m['sw']:.1f}"
    ofmt = lambda m: f"trades {m['n']}  win {m['win']:.0%}  avg {m['avg']:.2%}  worst {m['worst']:.1%} of account"
    ca = list(itertools.product(LOOKS, (1, 2, 3), (True, False)))
    cb = list(itertools.product(("condor", "put spread"), (0.10, 0.16, 0.25), (0.02, 0.04), (None, 0.5)))
    ra = {c: rot_stats(days, P, c, A0, "2025-01-01") for c in ca}
    rb = {c: spreads(days, spot, Q, *c, B0, "2025-01-01")[0] for c in cb}
    ba, bb = max(ca, key=lambda c: ra[c]["sharpe"]), max(cb, key=lambda c: rb[c]["sharpe"])

    def bench(s, e):
        y = yrs(max(s, days[0]), min(e, days[-1]))
        for n in P:
            show("  hold " + n, metrics([p for d, p in zip(days, P[n]) if s <= d < e], y))
        mix = [mean(P[n][i] / P[n][j0] for n in ("NIFTY 50", "GOLD")) for j0 in [next(i for i, d in enumerate(days) if d >= s)] for i, d in enumerate(days) if s <= d < e]
        show("  half NIFTY + half gold, never rebalanced", metrics(mix, y))
    if not HOLD:
        print("\nA. ROTATION, Apr 2008 - 2024 (lookback, number held, cash filter)")
        for c in sorted(ca, key=lambda c: -ra[c]["sharpe"]):
            show(str(c), ra[c], fmt(ra[c]))
        h = [rot_stats(days, P, ba, s, e) for s, e in ((A0, "2016-07-01"), ("2016-07-01", "2025-01-01"))]
        print("  winner by half:", " / ".join(f"{x['cagr']:.1%} DD {x['dd']:.0%}" for x in h))
        nog = {k: v for k, v in P.items() if k != "GOLD"}
        show("  winner without gold", rot_stats(days, nog, ba, A0, "2025-01-01"))
        show("  winner with a 5% stop", rot_stats(days, P, ba, A0, "2025-01-01", 0.05))
        show("  one position with a 5% stop", rot_stats(days, P, ("3+6+12m", 1, False), A0, "2025-01-01", 0.05))
        bench(A0, "2025-01-01")
        print("\nB. OPTION SPREADS, Mar 2012 - 2024, 5% of account at risk per trade, incl. 6% on capital (type, short delta, width, profit-take)")
        for c in sorted(cb, key=lambda c: -rb[c]["sharpe"]):
            show(str(c), rb[c], ofmt(rb[c]))
        show("  winner with double slippage", spreads(days, spot, Q, *bb, B0, "2025-01-01", slip=0.03)[0])
    else:
        s = "2025-01-01"
        print("\nUNSEEN 2025 to", days[-1])
        show(f"A {ba}", *(lambda m: (m, fmt(m)))(rot_stats(days, P, ba, s, END)))
        one = ("3+6+12m", 1, False)                       # best variant that keeps the one-position rule
        show(f"A one position {one}", *(lambda m: (m, fmt(m)))(rot_stats(days, P, one, s, END)))
        show("A one position with a 5% stop", rot_stats(days, P, one, s, END, 0.05))
        show("A with a 5% stop", rot_stats(days, P, ba, s, END, 0.05))
        show("A without gold", rot_stats(days, {k: v for k, v in P.items() if k != "GOLD"}, ba, s, END))
        m, log = spreads(days, spot, Q, *bb, s, END)
        show(f"B {bb}", m, ofmt(m))
        print("   trades:", " ".join(f"{b[:7]}:{r:+.1%}" for _, b, r in log))
        bench(s, END)
        fd = 1.08 ** yrs(s, days[-1])
        print(f"  FD at 8%: total {fd - 1:.1%}")


if __name__ == "__main__":
    main()
