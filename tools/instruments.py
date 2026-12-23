"""Same market view, different instrument: futures and bought options. python3 tools/instruments.py HISTORY_CACHE FO_FOLDER

Futures: NIFTY/BANK NIFTY near-month, 1x the account (no leverage), held long (or short) by the side of an N-day average.
Bought options: at each monthly expiry buy next month's NIFTY at-the-money call (or put) by trend, 5% of the account as premium.
Carry: buy the index, sell the future (what arbitrage funds do). All settings are shown, none is selected.
2025-2026 has been looked at before, so it is not an unseen test. Capital earns 6% as collateral.
"""
import sys
sys.argv.append("--holdout")
import opportunities as O
import csv, gzip, os
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from statistics import mean

FCOST = 0.0005                                            # per side: taxes, charges, slippage (assumption)


def futs(d):
    r = {}
    try:
        for x in csv.reader(gzip.open(os.path.join(O.FO, f"{d}.csv.gz"), "rt")):
            if x[1] == "F":
                r[(x[0], x[2])] = float(x[8])
    except FileNotFoundError:
        pass
    return d, r


def main():
    days, P = O.closes()
    days2 = [d for d in days if d >= "2012-03-01"]
    with ProcessPoolExecutor(4) as ex:
        F = dict(ex.map(futs, days2, chunksize=40))
    days2 = [d for d in days2 if F[d]]
    spot = {n: dict(zip(days, P[n])) for n in ("NIFTY 50", "BANK NIFTY")}
    sym = {"NIFTY 50": "NIFTY", "BANK NIFTY": "BANKNIFTY"}
    per = (("2012-2024", "2012-03-01", "2025-01-01"), ("2025-26", "2025-01-01", "2027"))
    pos = {d: i for i, d in enumerate(days)}
    print("FUTURES, no leverage")
    for n in sym:
        def side(d, w):
            i = pos[d]
            return 1 if P[n][i] > mean(P[n][i - w + 1:i + 1]) else -1
        for w in (20, 50, 100, 200):
            for short in (False, True):
                for tag, s, e in per:
                    dd, eq, cur = [d for d in days2 if s <= d < e], [1.0], 0
                    for a, b in zip(dd, dd[1:]):
                        want = side(a, w)
                        want = want if want > 0 or short else 0
                        exps = sorted(k[1] for k in F[a] if k[0] == sym[n] and k[1] > a and k in F[b])
                        if not exps:                      # no common contract in the files for these two days
                            eq.append(eq[-1] * O.CASH)
                            continue
                        x = (sym[n], exps[0])
                        g = O.CASH + want * (F[b][x] / F[a][x] - 1) - abs(want - cur) * FCOST
                        if want and (b == exps[0] or b > exps[0]):
                            g -= 2 * FCOST                # roll
                        eq.append(eq[-1] * g)
                        cur = want
                    O.show(f"{n} {w}d {'long/short' if short else 'long/flat'} {tag}", O.metrics(eq, O.yrs(dd[0], dd[-1])))
    print("\nBOUGHT NIFTY OPTIONS, monthly, held to expiry")
    Q = O.chain_data([d for d in days if d >= "2012-03-01"])
    for w in (20, 50, 200):
        for kind in ("trend", "always call", "always put"):
            if kind != "trend" and w != 20:
                continue
            for tag, s, e in per:
                dd = [d for d in days2 if s <= d < e and d in Q]
                cash, op, eq, res = 1.0, None, [1.0], []
                for d in dd[1:]:
                    cash *= O.CASH
                    S = spot["NIFTY 50"][d]
                    if op and d >= op[0][0]:
                        k = op[0]
                        v = max(0, (S - k[2]) if k[1] == "CE" else (k[2] - S))
                        cash += op[1] * v
                        res.append(v / op[2] - 1)
                        op = None
                    if not op:
                        ex_ = [k for k in sorted({k[0] for k in Q[d]}) if 20 <= (date.fromisoformat(k) - date.fromisoformat(d)).days <= 40]
                        if ex_:
                            i = pos[d]
                            up = P["NIFTY 50"][i] > mean(P["NIFTY 50"][i - w + 1:i + 1])
                            t = "CE" if kind == "always call" or (kind == "trend" and up) else "PE"
                            c = [k for k, v in Q[d].items() if k[0] == ex_[0] and k[1] == t and v[1] > 0]
                            if c:
                                k = min(c, key=lambda k: abs(k[2] - S))
                                px = Q[d][k][0] * 1.0165 + 0.0
                                q = cash * 0.05 / px
                                cash -= q * px
                                op = (k, q, px)
                    eq.append(cash + (op[1] * Q[d].get(op[0], (op[2],))[0] if op else 0))
                O.show(f"{kind} {w if kind == 'trend' else ''} {tag}", O.metrics(eq, O.yrs(dd[0], dd[-1])),
                       f"trades {len(res)}  win {mean(r > 0 for r in res):.0%}  expired worthless {mean(r <= -0.999 for r in res):.0%}  avg {mean(res):+.0%} of premium")
    print("\nCARRY: futures premium over the index with 20-40 days left, annualised")
    for n in sym:
        for y in range(2012, 2027):
            z = []
            for d in days2:
                if d[:4] == str(y):
                    for k, v in F[d].items():
                        t = (date.fromisoformat(k[1]) - date.fromisoformat(d)).days
                        if k[0] == sym[n] and 20 <= t <= 40:
                            z.append((v / spot[n][d] - 1) * 365 / t)
            print(f"  {n} {y}: {mean(z):.1%}" if z else f"  {n} {y}: n/a", end="")
        print()


if __name__ == "__main__":
    main()
