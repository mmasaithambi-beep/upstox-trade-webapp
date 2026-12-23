"""Can price, volume, futures OI, option OI, Greeks and FII/DII positioning together predict the index?

  python3 tools/model.py HISTORY_CACHE FO_FOLDER            # research on data to 2024
  python3 tools/model.py HISTORY_CACHE FO_FOLDER --robust   # was the winner luck? start-day and best-of-many placebo
  python3 tools/model.py HISTORY_CACHE FO_FOLDER "options+greeks+FII only" boost 10 --holdout  # chosen model, once, 2025 on

Needs numpy and scikit-learn; FO_FOLDER comes from tools/fetch_fo.py. NIFTY and BANK NIFTY only: no SENSEX option history.
Rules fixed before looking at any result:
  - features use data published after day t's close; the trade is filled at day t+1's open
  - walk-forward: each year 2016-2024 is predicted by a model trained only on earlier years, with overlap purged
  - buy when the forecast beats both round-trip costs and the average return in training; hold h days; 4.5% stop;
    long only, one position, live cost assumptions
  - choose by walk-forward Sharpe among models that use the option data; require it to beat price-only AND a placebo
"""
import csv, gzip, math, os, pickle, sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date
import numpy as np
HOLD, ROBUST = "--holdout" in sys.argv, "--robust" in sys.argv
sys.argv = [a for a in sys.argv if a not in ("--holdout", "--robust")]
FO = sys.argv.pop(2)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest as B
import research as R
from paper_trader import config as C, feeds

SYM = {"NIFTY 50": "NIFTY", "BANK NIFTY": "BANKNIFTY"}
COST, SLIP, FLAT, STOP = R.COST, R.SLIP, R.FLAT, 0.045
GROUPS = {
    "price": ["ret1", "ret5", "ret20", "d20", "d50", "d200", "rsi2", "rsi14", "pos20", "rv10", "rv20", "gap", "clv"],
    "volume": ["fvol", "ovol"],
    "futures": ["fut_doi1", "fut_doi5", "basis", "fut_build"],
    "option_oi": ["pcr_oi", "pcr_oi_chg", "pcr_vol", "call_doi", "put_doi", "pain", "call_wall", "put_wall"],
    "greeks": ["iv", "iv_chg", "skew", "term", "vrp", "gex", "net_delta", "theta", "vix_chg"],
    "participants": ["fii_fut", "fii_fut_chg", "fii_opt", "client_fut", "pro_fut"],
}
SETS = {"price only": ["price"], "price+volume+futures": ["price", "volume", "futures"],
        "options+greeks+FII only": ["option_oi", "greeks", "participants"], "everything": list(GROUPS)}
_N = np.vectorize(lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2))))


def black(f, k, t, v, call):
    d1 = (np.log(f / k) + v * v * t / 2) / (v * np.sqrt(t))
    d2 = d1 - v * np.sqrt(t)
    return np.where(call, f * _N(d1) - k * _N(d2), k * _N(-d2) - f * _N(-d1)), d1


def implied(p, f, k, t, call):
    lo, hi = np.full(len(k), 0.02), np.full(len(k), 2.0)
    for _ in range(35):
        m = (lo + hi) / 2
        up = black(f, k, t, m, call)[0] < p
        lo, hi = np.where(up, m, lo), np.where(up, hi, m)
    v = (lo + hi) / 2
    return np.where((v > 0.025) & (v < 1.9), v, np.nan)


def chain_day(args):
    """Raw per-day measures from one bhavcopy."""
    d, spots = args
    out = {}
    try:
        rows = list(csv.reader(gzip.open(os.path.join(FO, f"{d}.csv.gz"), "rt")))
    except FileNotFoundError:
        return d, out
    d0 = date.fromisoformat(d)
    for name, sym in SYM.items():
        S = spots.get(name)
        r = [x for x in rows if x[0] == sym]
        fut = sorted((x for x in r if x[1] == "F"), key=lambda x: x[2])
        o = [x for x in r if x[1] in ("CE", "PE") and x[2] > d]
        if not fut or not o or not S:
            continue
        m = {"fut_px": float(fut[0][8]), "fut_oi": sum(float(x[10]) for x in fut), "fvol_raw": sum(float(x[9]) for x in fut),
             "fut_dte": (date.fromisoformat(fut[0][2]) - d0).days}
        call = np.array([x[1] == "CE" for x in o])
        k, px, oi, doi, vol = [np.array([float(x[i] or 0) for x in o]) for i in (3, 7, 10, 11, 9)]
        px = np.where(vol > 0, px, np.array([float(x[8] or 0) for x in o]))
        ex = np.array([x[2] for x in o])
        days = {e: (date.fromisoformat(e) - d0).days for e in set(ex)}
        dte = np.array([days[e] for e in ex])
        near = (np.abs(k / S - 1) < 0.15) & (dte <= 70)
        c, p = call & near, ~call & near
        toi = oi[near].sum()
        if not toi or not oi[c].sum() or not vol[c].sum():
            continue
        m.update(ovol_raw=vol[near].sum(), pcr_oi=oi[p].sum() / oi[c].sum(), pcr_vol=vol[p].sum() / vol[c].sum(),
                 call_doi=doi[c].sum() / toi, put_doi=doi[p].sum() / toi)
        main = max((e for e in days if days[e] >= 3), key=lambda e: oi[ex == e].sum(), default=None)
        if not main:
            continue
        q = (ex == main) & near & (oi > 0)
        ks = np.unique(k[q])
        cost = [(oi[q & call] * np.maximum(0, s - k[q & call])).sum() + (oi[q & ~call] * np.maximum(0, k[q & ~call] - s)).sum() for s in ks]
        if not (q & call).any() or not (q & ~call).any():
            continue
        m.update(pain=ks[int(np.argmin(cost))] / S - 1, call_wall=k[q & call][np.argmax(oi[q & call])] / S - 1,
                 put_wall=k[q & ~call][np.argmax(oi[q & ~call])] / S - 1)
        # Forward per expiry from put-call parity at the strike nearest spot, then IV and Greeks.
        use = near & (px > 0.5) & (oi > 0) & (dte >= 1)
        iv, d1 = np.full(len(k), np.nan), np.full(len(k), np.nan)
        F = {}
        for e in days:
            z = use & (ex == e)
            both = np.intersect1d(k[z & call], k[z & ~call])
            if len(both) < 5:
                continue
            a = both[np.argmin(abs(both - S))]
            F[e] = a + px[z & call & (k == a)][0] - px[z & ~call & (k == a)][0]
            t = days[e] / 365
            iv[z] = implied(px[z], F[e], k[z], t, call[z])
            d1[z] = (np.log(F[e] / k[z]) + iv[z] ** 2 * t / 2) / (iv[z] * math.sqrt(t))
        if main not in F:
            continue

        def at(e, target, side):
            z = (ex == e) & np.isfinite(iv) & (call == side)
            return iv[z][np.argmin(abs(k[z] / F[e] - target))] if z.any() else np.nan
        T, sd = days[main] / 365, None
        atm = np.nanmean([at(main, 1, True), at(main, 1, False)])
        sd = atm * math.sqrt(T)
        far = [e for e in F if days[e] > days[main] + 14]
        ok = np.isfinite(iv)
        dens = np.exp(-d1[ok] ** 2 / 2) / math.sqrt(2 * math.pi)
        tt = dte[ok] / 365
        gam = dens / (S * iv[ok] * np.sqrt(tt))
        delt = np.where(call[ok], _N(d1[ok]), _N(d1[ok]) - 1)
        th = S * dens * iv[ok] / (2 * np.sqrt(tt)) / 365
        sg = np.where(call[ok], 1, -1)
        w = oi[ok]
        m.update(iv=atm, skew=(at(main, 1 - sd, False) - at(main, 1 + sd, True)) / atm,
                 term=np.nanmean([at(min(far), 1, True), at(min(far), 1, False)]) / atm - 1 if far else np.nan,
                 gex=(sg * gam * w).sum() / (gam * w).sum(), net_delta=(delt * w).sum() / (abs(delt) * w).sum(),
                 theta=(th * w).sum() / w.sum() / S)
        out[name] = m
    try:
        P = {x[0].strip().upper(): [float(v or 0) for v in x[1:13]] for x in csv.reader(open(os.path.join(FO, f"{d}.poi.csv"), encoding="latin1"))
             if len(x) > 12 and x[0].strip().upper() in ("CLIENT", "DII", "FII", "PRO")}
        net = lambda n: (P[n][0] - P[n][1]) / (P[n][0] + P[n][1])
        f = P["FII"]
        opt = (f[4] - f[6] - f[5] + f[7]) / (f[4] + f[5] + f[6] + f[7])
        out["poi"] = dict(fii_fut=net("FII"), client_fut=net("CLIENT"), pro_fut=net("PRO"), fii_opt=opt)
    except Exception:
        pass
    return d, out


def build():
    path = os.path.join(B.CACHE, f"features_{'hold' if HOLD else 'dev'}.pkl")
    if os.path.exists(path):
        return pickle.load(open(path, "rb"))
    ok = lambda d: HOLD or d < "2025"
    bars = {n: {str(feeds.day(x["t"])): x for x in B.history(C.ASSETS[n]["index"], "days", 1, 3000, date(2000, 1, 1)) if x["h"] > x["l"]} for n in SYM}
    vix = {str(feeds.day(x["t"])): x["c"] for x in B.history("NSE_INDEX|India VIX", "days", 1, 3000, date(2010, 1, 1))}
    days = [d for d in sorted(set(bars["NIFTY 50"]) & set(bars["BANK NIFTY"])) if ok(d) and d >= "2010"]
    with ProcessPoolExecutor(4) as ex:
        raw = dict(ex.map(chain_day, [(d, {n: bars[n][d]["c"] for n in SYM}) for d in days if d >= "2012"], chunksize=20))
    X = {}
    for n in SYM:
        b = [bars[n][d] for d in days]
        o, h, l, c = [np.array([x[z] for x in b]) for z in "ohlc"]
        r = np.diff(np.log(c), prepend=np.log(c[0]))
        ma = lambda a, w: np.array([a[max(0, i - w + 1):i + 1].mean() for i in range(len(a))])
        sd = lambda w: np.array([r[max(0, i - w + 1):i + 1].std() for i in range(len(r))]) * math.sqrt(250)

        def rsi(w):
            u = dn = 0.0
            z = []
            for x in r:
                u, dn = (u * (w - 1) + max(x, 0)) / w, (dn * (w - 1) + max(-x, 0)) / w
                z.append(100 * u / (u + dn) if u + dn else 50)
            return np.array(z)
        lag = lambda a, w: np.concatenate([np.full(w, np.nan), a[:-w]])
        col = lambda key: np.array([raw.get(d, {}).get(n, {}).get(key, np.nan) for d in days], float)
        poi = lambda key: np.array([raw.get(d, {}).get("poi", {}).get(key, np.nan) for d in days], float)

        def rel(a):
            return np.array([a[i] / np.nanmean(a[i - 20:i]) - 1 if i >= 20 and np.isfinite(a[i - 20:i]).sum() > 10 else np.nan for i in range(len(a))])
        hi, lo = [np.array([fn(a[max(0, i - 19):i + 1]) for i in range(len(a))]) for fn, a in ((max, h), (min, l))]
        foi, vx = col("fut_oi"), np.array([vix.get(d, np.nan) for d in days])
        f = dict(ret1=r, ret5=c / lag(c, 5) - 1, ret20=c / lag(c, 20) - 1, d20=c / ma(c, 20) - 1, d50=c / ma(c, 50) - 1, d200=c / ma(c, 200) - 1,
                 rsi2=rsi(2), rsi14=rsi(14), pos20=(c - lo) / (hi - lo), rv10=sd(10), rv20=sd(20), gap=o / lag(c, 1) - 1, clv=(c - l) / (h - l),
                 fvol=rel(col("fvol_raw")), ovol=rel(col("ovol_raw")), fut_doi1=foi / lag(foi, 1) - 1, fut_doi5=foi / lag(foi, 5) - 1,
                 basis=(col("fut_px") / c - 1) * 365 / np.maximum(col("fut_dte"), 3), vix_chg=vx / lag(vx, 5) - 1)
        f["fut_build"] = np.sign(r) * f["fut_doi1"]            # + long build-up / short covering split by sign
        for key in ("pcr_oi", "pcr_vol", "call_doi", "put_doi", "pain", "call_wall", "put_wall", "iv", "skew", "term", "gex", "net_delta", "theta"):
            f[key] = col(key)
        f.update(pcr_oi_chg=f["pcr_oi"] - lag(f["pcr_oi"], 5), iv_chg=f["iv"] / lag(f["iv"], 5) - 1, vrp=f["iv"] - f["rv20"])
        for key in ("fii_fut", "client_fut", "pro_fut", "fii_opt"):
            f[key] = poi(key)
        f["fii_fut_chg"] = f["fii_fut"] - lag(f["fii_fut"], 5)
        X[n] = f
    res = days, {n: [bars[n][d] for d in days] for n in SYM}, X
    pickle.dump(res, open(path, "wb"))
    return res


def fwd(b, h):
    o = np.array([x["o"] for x in b])
    y = np.full(len(o), np.nan)
    y[:-h - 1] = o[h + 1:] / o[1:-h] - 1                   # next open to the open h days later
    return y


def make(kind):
    from sklearn.pipeline import make_pipeline
    from sklearn.impute import SimpleImputer
    from sklearn.preprocessing import QuantileTransformer
    from sklearn.linear_model import Ridge
    from sklearn.ensemble import ExtraTreesRegressor, HistGradientBoostingRegressor
    if kind == "ridge":
        return make_pipeline(SimpleImputer(strategy="median", keep_empty_features=True), QuantileTransformer(n_quantiles=100, output_distribution="normal"), Ridge(alpha=300))
    if kind == "forest":
        return make_pipeline(SimpleImputer(strategy="median", keep_empty_features=True), ExtraTreesRegressor(300, min_samples_leaf=40, max_features=0.4, n_jobs=1, random_state=0))
    return HistGradientBoostingRegressor(max_iter=80, learning_rate=0.04, max_leaf_nodes=8, min_samples_leaf=60, l2_regularization=10, random_state=0)


def walk(days, bars, X, cols, kind, h, years, shift=0):
    """Out-of-sample forecasts and entry flags, year by year."""
    M = {n: np.column_stack([X[n][c] for c in cols]) for n in SYM}
    if shift:                                             # placebo: features from an unrelated date
        M = {n: np.roll(m, shift, axis=0) for n, m in M.items()}
    Y = {n: fwd(bars[n], h) for n in SYM}
    D = np.array(days)
    pred = {n: np.full(len(D), np.nan) for n in SYM}
    go = {n: np.zeros(len(D), bool) for n in SYM}
    for y in years:
        s, e = np.searchsorted(D, str(y)), np.searchsorted(D, str(y + 1))
        s0 = np.searchsorted(D, "2012-03")
        tr = np.arange(s0, s - h - 2)
        A = np.vstack([M[n][tr] for n in SYM])
        t = np.concatenate([Y[n][tr] for n in SYM])
        g = np.isfinite(t)
        md = make(kind).fit(A[g], np.clip(t[g], -0.1, 0.1))
        bar = max(2 * (COST + SLIP), t[g].mean())
        for n in SYM:
            pred[n][s:e] = md.predict(M[n][s:e])
            go[n][s:e] = pred[n][s:e] > bar
    return pred, go


def trade(days, bars, pred, go, h, start, end, alloc=1.0, cap=100_000.0):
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
        j = i - 1
        can = [n for n in SYM if go[n][j]]
        best = max(can, key=lambda n: pred[n][j]) if can else None
        if pos and i - pos["i"] >= h:
            if best == pos["n"]:
                pos["i"] = i                              # forecast still good: keep holding, no cost
            else:
                sell(bars[pos["n"]][i]["o"], i, "time")
        if not pos and best:
            f = bars[best][i]["o"] * (1 + SLIP)
            q = (cash * alloc - FLAT) / (f * (1 + COST))
            fee = q * f * COST + FLAT
            cash -= q * f + fee
            pos = dict(n=best, e=f, q=q, fee=fee, i=i, d=days[i], stop=f * (1 - STOP))
        if pos and bars[pos["n"]][i]["l"] <= pos["stop"]:
            sell(min(pos["stop"], bars[pos["n"]][i]["o"]), i, "stop")
        eq.append(cash + (pos["q"] * bars[pos["n"]][i]["c"] if pos else 0))
    if pos:
        last = max(i for i in range(len(days)) if days[i] < end)
        sell(bars[pos["n"]][last]["c"], last, "period end")
        eq[-1] = cash
    return eq, trades


def rank_ic(a, b):
    g = np.isfinite(a) & np.isfinite(b)
    if g.sum() < 200:
        return np.nan
    rk = lambda z: np.argsort(np.argsort(z))
    return np.corrcoef(rk(a[g]), rk(b[g]))[0, 1]


def _job(a):
    data, cols, kind, h, years, shift, end = a
    pred, go = walk(*data, cols, kind, h, years, shift)
    return R.stats(*trade(data[0], data[1], pred, go, h, str(years[0]), end)), rank_ic(
        np.concatenate([pred[n] for n in SYM]), np.concatenate([fwd(data[1][n], h) for n in SYM]))


def robust(data, cols):
    """Two luck checks on the winner, 2016-2024 only."""
    days, bars, X = data
    years, best = range(2016, 2025), ("options+greeks+FII only", "boost", 10)
    pred, go = walk(days, bars, X, cols(best[0]), best[1], best[2], years)
    st = [d for d in days if d >= "2016"][:10]
    v = [R.stats(*trade(days, bars, pred, go, 10, d, "2025")) for d in st]
    print("winner started on each of 10 consecutive days: sharpe", " ".join(f"{x['sharpe']:.2f}" for x in v), f"mean {np.mean([x['sharpe'] for x in v]):.2f}")
    for a in range(2016, 2025):
        R.show(f"  {a}", R.stats(*trade(days, bars, pred, go, 10, str(a), str(a + 1))))
    f10 = np.concatenate([fwd(bars[n], 10)[(np.array(days) >= "2016")] for n in SYM])
    g = np.concatenate([go[n][(np.array(days) >= "2016")] for n in SYM])
    z = np.isfinite(f10)
    print(f"average next-10-day return: buy signal {f10[z & g].mean():.2%} ({(z & g).mean():.0%} of days), no signal {f10[z & ~g].mean():.2%}")
    combos = [(s, k, h) for s in SETS if "option_oi" in SETS[s] for k in ("ridge", "forest", "boost") for h in (3, 5, 10)]
    shifts = [int(x) for x in np.linspace(250, len(days) - 250, 16)]
    jobs = [(data, cols(s), k, h, years, x, "2025") for x in shifts for s, k, h in combos]
    with ProcessPoolExecutor(4) as ex:
        sh = np.array([r[0]["sharpe"] for r in ex.map(_job, jobs)]).reshape(len(shifts), -1)
    top = sh.max(axis=1)
    print(f"best of {len(combos)} models on placebo data, {len(shifts)} runs: median {np.median(top):.2f}, range {top.min():.2f} to {top.max():.2f}: {np.round(np.sort(top), 2)}")


def main():
    data = days, bars, X = build()
    allc = [c for g in GROUPS.values() for c in g]
    D = np.array(days)
    s0, mid = np.searchsorted(D, "2012-03"), np.searchsorted(D, "2018-07")
    print("days", days[s0], "to", days[-1], " coverage:", {c: f"{np.isfinite(X['NIFTY 50'][c][s0:]).mean():.0%}" for c in ("pcr_oi", "iv", "gex", "fii_fut")})
    years = range(2016, 2025)
    cols = lambda s: [c for g in SETS[s] for c in GROUPS[g]]
    if ROBUST:
        return robust(data, cols)
    if not HOLD:
        print("\nSingle-signal rank correlation with the next 5 days' return (first half / second half; NIFTY+BANK NIFTY). |0.03| is about noise level")
        res = []
        for g, cs in GROUPS.items():
            for c in cs:
                p = [np.mean([rank_ic(X[n][c][a:b], fwd(bars[n], 5)[a:b]) for n in SYM]) for a, b in ((s0, mid), (mid, len(D)))]
                res.append((c, g, *p))
        for c, g, a, b in sorted(res, key=lambda z: -min(abs(z[2]), abs(z[3])) * (1 if z[2] * z[3] > 0 else -1)):
            print(f"  {c:12s} {g:12s} {a:+.3f} / {b:+.3f} {'consistent' if a * b > 0 and min(abs(a), abs(b)) > .03 else ''}")
        combos = [(s, k, h) for s in SETS for k in ("ridge", "forest", "boost") for h in (3, 5, 10)]
        with ProcessPoolExecutor(4) as ex:
            out = dict(zip(combos, ex.map(_job, [(data, cols(s), k, h, years, 0, "2025") for s, k, h in combos])))
        print("\nWalk-forward 2016-2024, after costs")
        for c, (st, ic) in sorted(out.items(), key=lambda z: -z[1][0]["sharpe"]):
            R.show(f"IC {ic:+.3f} {c[0]} {c[1]} h={c[2]}", st)
        for s in SETS:
            v = [out[c][0]["sharpe"] for c in combos if c[0] == s]
            print(f"  {s:26s} mean sharpe {np.mean(v):.2f}")
        for n in SYM:
            R.show("buy and hold " + n, R.hold(n, days, bars, "2016", "2025"))
        best = max((c for c in combos if "option_oi" in SETS[c[0]]), key=lambda c: out[c][0]["sharpe"])
        print("\nBest model using option data:", best)
        sh = [int(x) for x in np.linspace(250, len(D) - 250, 40)]
        with ProcessPoolExecutor(4) as ex:
            pl = [r[0]["sharpe"] for r in ex.map(_job, [(data, cols(best[0]), best[1], best[2], years, x, "2025") for x in sh])]
        real = out[best][0]["sharpe"]
        print(f"placebo (features moved to unrelated dates, {len(pl)} runs): median sharpe {np.median(pl):.2f}, 95th pct {np.percentile(pl, 95):.2f}; "
              f"real {real:.2f} beats {np.mean([real > x for x in pl]):.0%}")
    else:
        s, k, h = sys.argv[2], sys.argv[3], int(sys.argv[4])
        for cfg in ((s, k, h), ("price only", k, h)):
            pred, go = walk(days, bars, X, cols(cfg[0]), k, h, [2025, 2026])
            for al in (1.0, 0.5):
                eq, tr = trade(days, bars, pred, go, h, "2025", "2027", al)
                R.show(f"{cfg[0]} {k} h={h}, {al:.0%} per trade", R.stats(eq, tr))
            rng, r = np.random.default_rng(1), np.array([t["ret"] for t in tr])
            bt = rng.choice(r, (5000, len(r))).mean(axis=1)
            held = sum((date.fromisoformat(t["d1"]) - date.fromisoformat(t["d0"])).days for t in tr) / 720
            z = np.array([d >= "2025" for d in days])
            f, g = [np.concatenate([q[n][z] for n in SYM]) for q in ({n: fwd(bars[n], h) for n in SYM}, go)]
            w = np.isfinite(f)
            print(f"   average trade 95% interval {np.percentile(bt, 2.5):.2%} to {np.percentile(bt, 97.5):.2%}; invested about {held:.0%} of the time; "
                  f"next-{h}-day return with buy signal {f[w & g].mean():.2%}, without {f[w & ~g].mean():.2%}")
            for y in ("2025", "2026"):
                R.show(f"   {y} only, 100%", R.stats(*trade(days, bars, pred, go, h, y, str(int(y) + 1))))
        for n in SYM:
            R.show("buy and hold " + n, R.hold(n, days, bars, "2025", "2027"))


if __name__ == "__main__":
    main()
