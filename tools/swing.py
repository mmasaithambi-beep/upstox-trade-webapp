"""Cut losses short, let profits run: stop-loss trades in individual shares. Needs numpy.

python3 tools/swing.py HISTORY_CACHE CASH_FOLDER [--holdout SIGNAL EXIT]

Universe: the 200 most-traded NSE shares at the time (delisted ones included). Signal at a close, buy at the next open.
Risk 1% of the account to the stop, at most 20% of the account in a share and 10 shares; no borrowing; idle cash earns 6%.
A stop that is gapped through fills at the open. If stop and target are both touched in a day, the stop is assumed.
A day locked at one price cannot be traded. 0.25% cost per side. Chosen from 16 settings on data to 2024.
"""
import itertools, os, random, sys
import numpy as np
from concurrent.futures import ProcessPoolExecutor
from datetime import date
HOLD = sys.argv[sys.argv.index("--holdout") + 1:] if "--holdout" in sys.argv else None
HIST, CASH = sys.argv[1:3]
NPZ = os.path.join(HIST, "shares.npz")
SIGNALS = ("55-day high", "1-year high", "strong + dip", "top momentum")
EXITS = {"target 1.5R": (2, 1.5, None), "target 3R": (2, 3, None), "trail 3 ATR": (3, None, 3), "trail 5 ATR": (5, None, 5)}
D = {}


def build():
    sys.argv = ["x", HIST, CASH, "--holdout"]
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import stocks as T
    T.HOLD = True
    T.G["ohlc"] = {}
    days, A = T.load()
    names = sorted(k for k, v in A.items() if len(v) > 260)
    col = {k: j for j, k in enumerate(names)}
    X = np.full((5, len(days), len(names)), np.nan, dtype=np.float32)
    for (k, i), v in T.G["ohlc"].items():
        if k in col:
            X[:, i, col[k]] = v
    top = np.zeros(X.shape[1:], bool)                     # monthly universe, from the previous 126 days only
    for i in range(252, len(days), 21):
        w = X[4, i - 125:i + 1:5]
        ok = (~np.isnan(w)).sum(0) >= 24
        m = np.where(ok, np.nanmedian(np.where(ok, w, 0), 0), -1)
        top[i:i + 21, np.argsort(-m)[:200]] = True
    keep = top.any(0)
    nd = {str(T.O.feeds.day(x["t"])): x["c"] for x in T.O.B.history(T.O.KEYS["NIFTY 50"], "days", 1, 3000, date(2005, 1, 1))}
    z, nif = None, []
    for d in days:
        z = nd.get(d, z)
        nif.append(z)
    np.savez(NPZ, X=X[:, :, keep], top=top[:, keep], days=np.array(days), names=np.array(names)[keep], nif=np.array(nif, float))


def roll(a, n, f):
    v = np.lib.stride_tricks.sliding_window_view(a, n, axis=0)
    out = np.full(a.shape, np.nan, np.float32)
    for s in range(0, a.shape[1], 100):                   # in blocks, to limit memory
        out[n - 1:, s:s + 100] = f(v[:, s:s + 100], axis=-1)
    return out


def prepare():
    z = np.load(NPZ)
    o, h, l, c, _ = z["X"]
    F = c.copy()                                          # last known close
    for i in range(1, len(F)):
        F[i] = np.where(np.isnan(F[i]), F[i - 1], F[i])
    p = np.vstack([np.full((1, F.shape[1]), np.nan, np.float32), F[:-1]])
    tr = np.fmax(np.fmax(h, p) - np.fmin(l, p), 0)
    cs = np.cumsum(np.nan_to_num(tr), 0)
    atr = np.full(F.shape, np.nan, np.float32)
    atr[20:] = (cs[20:] - cs[:-20]) / 20
    ret = np.nan_to_num(F / p - 1)
    s1, s2 = np.cumsum(ret, 0, dtype=float), np.cumsum(ret ** 2, 0, dtype=float)
    mom = np.full(F.shape, -np.inf)
    vol = np.sqrt(np.maximum((s2[252:] - s2[:-252]) / 252 - ((s1[252:] - s1[:-252]) / 252) ** 2, 1e-8))
    mom[252:] = np.nan_to_num((F[252:] / F[:-252] - 1 + F[252:] / F[126:-126] - 1) / vol, nan=-np.inf)
    csum = np.cumsum(np.nan_to_num(F), 0, dtype=float)
    ma = lambda n: np.vstack([np.full((n, F.shape[1]), np.nan), (csum[n:] - csum[:-n]) / n])
    ok = z["top"] & ~np.isnan(c) & np.isfinite(mom) & (atr > 0.005 * F)
    prev = lambda n: np.vstack([np.full((1, F.shape[1]), np.nan, np.float32), roll(F, n, np.max)[:-1]])
    rk = np.argsort(np.argsort(-np.where(ok, mom, -np.inf), 1), 1)
    up = F > ma(200)
    sig = {"55-day high": ok & (F > prev(55)), "1-year high": ok & (F > prev(250)),
           "strong + dip": ok & up & (rk < 60) & (F < np.vstack([np.full((3, F.shape[1]), np.inf), F[:-3]]) * 0.95),
           "top momentum": ok & up & (rk < 20), "random": ok}
    D.update(o=o, h=h, l=l, c=c, F=F, atr=atr, mom=mom, sig=sig, days=[str(d) for d in z["days"]], names=z["names"], nif=z["nif"])


def sim(sg, ex, start, end, seed=None, risk=0.01, cost=0.0025, cap=0.20, slots=10, log=None):
    """seed: ignore a random fifth of the signals, to see how much depends on which trades happen to be taken."""
    k, tgt, tr = EXITS[ex]
    o, h, l, c, F, atr, mom, days = (D[x] for x in ("o", "h", "l", "c", "F", "atr", "mom", "days"))
    rng = random.Random(seed)
    ix = [i for i, d in enumerate(days) if start <= d < end]
    cash, pos, eq, res = 1.0, {}, [1.0], []
    for i in ix[1:]:
        cash *= 1.06 ** (1 / 247)
        if len(pos) < slots:                              # entries at today's open, from yesterday's signals
            cand = [j for j in np.flatnonzero(D["sig"][sg][i - 1]) if j not in pos]
            if seed is not None:
                cand = [j for j in cand if rng.random() > 0.2]
            cand.sort(key=(lambda j: rng.random()) if sg == "random" else (lambda j: -mom[i - 1, j]))
            for j in cand[:slots - len(pos)]:
                p = float(o[i, j])
                if np.isnan(p) or h[i, j] == l[i, j]:
                    continue
                r = k * float(atr[i - 1, j])
                if r <= 0 or r >= 0.5 * p:
                    continue
                w = min(eq[-1] * risk / r, eq[-1] * cap / p, cash / (p * (1 + cost)))
                if w * p < 0.02 * eq[-1]:
                    continue
                cash -= w * p * (1 + cost)
                pos[j] = dict(n=w, p=p, r=r, stop=p - r, hi=p, i=i, last=i)
        for j, x in list(pos.items()):
            if np.isnan(c[i, j]):
                if i - x["last"] > 20:                    # stopped trading: assume half is lost
                    out = float(F[i, j]) * 0.5
                else:
                    continue
            else:
                x["last"], out = i, None
                if h[i, j] > l[i, j]:
                    op = float(o[i, j]) if i > x["i"] else x["p"]
                    if l[i, j] <= x["stop"]:
                        out = min(op, x["stop"])
                    elif tgt and h[i, j] >= x["p"] + tgt * x["r"]:
                        out = max(op, x["p"] + tgt * x["r"])
                    elif tgt and i - x["i"] >= 60:
                        out = float(c[i, j])
            if out is not None:
                cash += x["n"] * out * (1 - cost)
                pnl = x["n"] * (out * (1 - cost) - x["p"] * (1 + cost))
                res.append((pnl / (x["n"] * x["r"]), pnl / eq[-1], i - x["i"]))
                if log is not None:
                    log.append((str(D["names"][j]), days[x["i"]], days[i], round(pnl / (x["n"] * x["r"]), 1)))
                del pos[j]
            elif tr:
                x["hi"] = max(x["hi"], float(c[i, j]))
                x["stop"] = max(x["stop"], x["hi"] - tr * float(atr[i, j]))
        eq.append(cash + sum(x["n"] * float(F[i, j]) for j, x in pos.items()))
    e = np.array(eq)
    y = (date.fromisoformat(days[ix[-1]]) - date.fromisoformat(days[ix[0]])).days / 365.25
    R = np.array([x[0] for x in res])
    rr = e[1:] / e[:-1] - 1
    yr = {}
    for a, i in enumerate(ix):
        yr[days[i][:4]] = e[a]
    v = [1.0] + list(yr.values())
    return dict(cagr=e[-1] ** (1 / y) - 1, total=e[-1] - 1, dd=(1 - e / np.maximum.accumulate(e)).max(), sharpe=(rr.mean() - 1.06 ** (1 / 247) + 1) / rr.std() * 247 ** 0.5,
                n=len(R) / y, win=(R > 0).mean(), aw=R[R > 0].mean(), al=-R[R <= 0].mean(), exp=R.mean(), days=np.mean([x[2] for x in res]),
                yrs={k: b / a - 1 for k, a, b in zip(yr, v, v[1:])})


def job(a):
    return sim(*a[0], **a[1])


def avg(ms):
    return {k: float(np.mean([m[k] for m in ms])) for k in ms[0] if k != "yrs"} | dict(lo=min(m["cagr"] for m in ms), hi=max(m["cagr"] for m in ms))


def show(t, m):
    print(f"{t:34s} {m['cagr']:6.1%}/yr DD {m['dd']:4.0%} sharpe {m['sharpe']:5.2f} | win {m['win']:4.0%}  avg win {m['aw']:.2f}R  avg loss {m['al']:.2f}R  payoff {m['aw'] / m['al']:.2f}  per trade {m['exp']:+.2f}R | "
          f"{m['n']:4.0f} trades/yr, {m['days']:3.0f} days" + (f" | range {m['lo']:.1%}..{m['hi']:.1%}" if "lo" in m else ""), flush=True)


def many(jobs):
    with ProcessPoolExecutor(4) as ex:
        return list(ex.map(job, jobs))


def main():
    if not os.path.exists(NPZ):
        build()
    prepare()
    print("shares", len(D["names"]), D["days"][0], "to", D["days"][-1])
    a, b = "2011-04-01", "2025-01-01"
    if not HOLD:
        g = list(itertools.product(SIGNALS, EXITS))
        seeds = (1, 2, 3)
        r = many([((s, x, a, b, sd), {}) for s, x in g for sd in seeds])
        t = {c: avg(r[i * 3:i * 3 + 3]) for i, c in enumerate(g)}
        for c in sorted(g, key=lambda c: -t[c]["sharpe"]):
            show(" / ".join(c), t[c])
        w = max(g, key=lambda c: t[c]["sharpe"])
        print("\nCHOSEN", w)
        r = many([(("random", w[1], a, b, sd), {}) for sd in range(12)] + [((*w, a, b, sd), {}) for sd in range(12)]
                 + [((*w, a, b, sd), dict(risk=q)) for q in (0.005, 0.02) for sd in range(4)] + [((*w, a, b, sd), dict(cost=0.005)) for sd in range(4)]
                 + [((*w, *z, sd), {}) for z in ((a, "2018-01-01"), ("2018-01-01", b)) for sd in range(4)] + [((*w, a, b), {})])
        for n, q in (("random shares, same exit", r[:12]), ("chosen, 12 runs", r[12:24]), ("risk 0.5% a trade", r[24:28]), ("risk 2% a trade", r[28:32]), ("double costs", r[32:36]), ("2011-2017", r[36:40]), ("2018-2024", r[40:44])):
            show(n, avg(q))
        ys = r[-1]["yrs"]
        print("by year:", " ".join(f"{k}:{v:+.0%}" for k, v in ys.items()), f"| years of 30% or more: {sum(v >= .3 for v in ys.values())} of {len(ys)}, losing: {sum(v < 0 for v in ys.values())}")
        i0 = next(i for i, d in enumerate(D["days"]) if d >= a)
        n = D["nif"][i0:next(i for i, d in enumerate(D["days"]) if d >= b)]
        print(f"NIFTY 50 {(n[-1] / n[0]) ** (1 / 13.75) - 1:.1%}/yr")
    else:
        w = tuple(HOLD[:2])
        for z in (("2025-01-01", "2027"), ("2025-01-01", "2026-01-01"), ("2026-01-01", "2027")):
            show(f"{z[0][:4]}-{z[1][:4]}", avg(many([((*w, *z, sd), {}) for sd in range(12)])))
        show("double costs", avg(many([((*w, "2025-01-01", "2027", sd), dict(cost=0.005)) for sd in range(12)])))
        show("risk 2%", avg(many([((*w, "2025-01-01", "2027", sd), dict(risk=0.02)) for sd in range(12)])))
        lg = []
        show("all signals", sim(*w, "2025-01-01", "2027", log=lg))
        print("best", sorted(lg, key=lambda x: -x[3])[:5], "\nworst", sorted(lg, key=lambda x: x[3])[:5])


if __name__ == "__main__":
    main()
