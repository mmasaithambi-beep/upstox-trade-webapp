"""What if gold and shares fall together? python3 tools/defence.py HISTORY_CACHE FO_FOLDER

Compares ways of stepping aside, all built on the same monthly top-2 rotation. 2008-2024 is the evidence for choosing;
2025-2026 has already been looked at, so it is shown for information and is no longer an unseen test.
"""
import sys
sys.argv.append("--holdout")
import opportunities as O
from datetime import date
from statistics import mean, stdev

FD = 1.08 ** (1 / 247)


def run(days, P, mode, off, start, end):
    ix = [i for i, d in enumerate(days) if start <= d < end]
    eq, w, pend, cashdays = [1.0], {}, None, 0.0
    ma = lambda k, i: mean(P[k][i - 199:i + 1])
    score = lambda k, i: mean(P[k][i] / P[k][i - l] - 1.06 ** (l / 247) for l in (63, 126, 250))
    for n, i in enumerate(ix[1:], 1):
        g = sum(v * P[k][i] / P[k][i - 1] for k, v in w.items()) + (1 - sum(w.values())) * O.CASH
        w = {k: v * P[k][i] / P[k][i - 1] / g for k, v in w.items()}
        e = eq[-1] * g
        if pend is not None:
            e *= 1 - O.SIDE * sum(abs(pend.get(k, 0) - w.get(k, 0)) for k in set(pend) | set(w))
            w, pend = dict(pend), None
        cashdays += 1 - sum(w.values())
        if (n - 1) % 21 == off:
            pick = sorted(P, key=lambda k: -score(k, i))[:2]
            if mode == "cash filter":
                pick = [k for k in pick if score(k, i) > 0]
            if mode in ("200-day filter", "200-day filter, weekly exit"):
                pick = [k for k in pick if P[k][i] > ma(k, i)]
            if mode == "both filters":
                pick = [k for k in pick if P[k][i] > ma(k, i) and score(k, i) > 0]
            pend = {k: 0.5 for k in pick}
            if mode == "size by volatility":
                r = [sum(0.5 * (P[k][j] / P[k][j - 1] - 1) for k in pick) for j in range(i - 59, i + 1)]
                pend = {k: 0.5 * min(1, 0.10 / (stdev(r) * 247 ** 0.5)) for k in pick}
        elif mode.endswith("weekly exit") and (n - 1) % 5 == off % 5 and any(P[k][i] < ma(k, i) for k in w):
            pend = {k: v for k, v in w.items() if P[k][i] >= ma(k, i)}
        eq.append(e)
    return eq, cashdays / len(ix), w if pend is None else pend


def main():
    days, P = O.closes()
    last = len(days) - 1
    print("AS OF", days[-1])
    P2 = {n: list(v) for n, v in P.items()}
    b = {str(O.feeds.day(x["t"])): x["c"] for x in O.B.history("NSE_EQ|INF204KC1402", "days", 1, 3000, date(2005, 1, 1))}
    P2["SILVER (ETF)"] = [b.get(d) for d in days]
    for n, v in P2.items():
        x = [(p, d) for p, d in zip(v, days) if p and d >= "2025"]
        hi, now = max(x), x[-1][0]
        full = [p for p in v if p]
        print(f"  {n:13s} now {now:10.2f}  peak since 2025 {hi[0]:10.2f} on {hi[1]}  fall {now / hi[0] - 1:6.1%}  1m {now / full[-22] - 1:6.1%}  3m {now / full[-64] - 1:6.1%}  "
              f"vs 200-day avg {now / mean(full[-200:]) - 1:6.1%}")
    # Months in which NIFTY and gold both fell
    me = [i for i in range(last) if days[i][:7] != days[i + 1][:7]]
    mo = [(days[b][:7], P["NIFTY 50"][b] / P["NIFTY 50"][a] - 1, P["GOLD"][b] / P["GOLD"][a] - 1) for a, b in zip(me, me[1:])]
    both = [m for m in mo if m[1] < 0 and m[2] < 0]
    print(f"\nmonths {len(mo)}: NIFTY down {sum(m[1] < 0 for m in mo)}, gold down {sum(m[2] < 0 for m in mo)}, both down {len(both)} ({len(both) / len(mo):.0%})")
    print("  both down over 3%:", [(m[0], f"{m[1]:.1%}", f"{m[2]:.1%}") for m in both if m[1] < -.03 and m[2] < -.03])
    modes = ["always invested", "cash filter", "200-day filter", "200-day filter, weekly exit", "both filters", "size by volatility"]
    out = {}
    for tag, s, e in (("2008-04 to 2024", "2008-04-01", "2025-01-01"), ("2025-2026 (already seen)", "2025-01-01", "2027"), ("  2026 only", "2026-01-01", "2027")):
        y = O.yrs(s, min(e, days[-1]))
        print("\n" + tag)
        for m in modes:
            rs = [run(days, P, m, o, s, e) for o in range(0, 21, 3)]
            ms = [O.metrics(r[0], y) for r in rs]
            a = {k: mean(x[k] for x in ms) for k in ms[0]}
            dl = days[[i for i, d in enumerate(days) if s <= d < e][0]:]
            bm = []
            for r in rs:
                v = dict(zip(dl, r[0]))
                ends = [d for d, z in zip(dl, dl[1:] + ["9999-99"]) if d[:7] != z[:7]]
                bd = {x[0] for x in both}
                bm += [v[q] / v[p] - 1 for p, q in zip(ends, ends[1:]) if q in v and q[:7] in bd]
            O.show(m, a, f"worst DD {max(x['dd'] for x in ms):.0%}  in cash {mean(r[1] for r in rs):.0%}  avg both-down month {mean(bm):.1%} (worst {min(bm):.1%})" if bm else "")
        for f in (0.5, 0.33):
            ms = []
            for o in range(0, 21, 3):
                q = run(days, P, "always invested", o, s, e)[0]
                ms.append(O.metrics([f * x + (1 - f) * FD ** i for i, x in enumerate(q)], y))
            O.show(f"{f:.0%} rotation + {1 - f:.0%} FD", {k: mean(x[k] for x in ms) for k in ms[0]})
    print("\nTODAY's holdings under each rule if rebalanced at the last close:")
    for m in modes:
        s = days[last - 21]
        print("  ", m, run(days, P, m, 20, s, "2027")[2])


if __name__ == "__main__":
    main()
