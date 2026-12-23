"""Does a stop-loss help the monthly 10-share method? python3 tools/share_stops.py CASH_FOLDER
Replays the paper-trading engine (real charges, INR 1,00,000) with each stop, from 7 start days three trading days apart.
A stop is checked at the close and sold at the next close; the money waits in cash until the next monthly review."""
import glob, os, sys
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from statistics import mean
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paper_trader import shares as P
STOPS = [None] + [("cost", x) for x in (.08, .10, .15, .20, .25)] + [("peak", x) for x in (.15, .20, .25, .30)]
PER = (("2011-04-01", "2025-01-01"), ("2025-01-01", "2099"))


def job(per):
    m, acc, n = P.Market(P.Splits()), {(st, o): (P.fresh(), []) for st in STOPS for o in range(0, 21, 3)}, 0
    rank, memo = m.rank, {}

    def fast(cap):
        if memo.get("day") != m.i:
            memo.update(day=m.i, r=rank(1e12))
        return [k for k in memo["r"][0] if m.raw[k] <= cap], memo["r"][1]
    m.rank = fast
    for f in sorted(glob.glob(os.path.join(sys.argv[1], "*.csv.gz"))):
        d = os.path.basename(f)[:10]
        if d >= per[1]:
            break
        m.add(d, P.read(f))
        if d >= per[0]:
            for (st, o), (s, log) in acc.items():
                if n >= o:
                    P.step(s, m, log, st)
            n += 1
    out = {}
    for (st, o), (s, log) in acc.items():
        e = [x for _, x in s["equity"]]
        y = (date.fromisoformat(s["last_day"]) - date.fromisoformat(s["equity"][0][0])).days / 365.25
        pk = dd = 0
        for x in e:
            pk = max(pk, x)
            dd = max(dd, 1 - x / pk)
        t = [x["percent"] for x in log if x["event"] == "SELL"]
        out.setdefault(st, []).append(((e[-1] / P.START_CASH) ** (1 / y) - 1, dd, mean(x > 0 for x in t), mean(x for x in t if x > 0), mean(x for x in t if x <= 0), min(t), len(t) / y))
    return out


if __name__ == "__main__":
    with ProcessPoolExecutor(2) as ex:
        for per, out in zip(PER, ex.map(job, PER)):
            print("\n" + per[0][:4], "to", "2024" if per[1] < "2026" else "now")
            for st, v in out.items():
                a = [mean(x) for x in zip(*v)]
                print(f"{'no stop' if not st else f'{st[1]:.0%} below ' + ('buying price' if st[0] == 'cost' else 'highest close'):26s} {a[0]:6.1%}/yr (range {min(x[0] for x in v):.1%}..{max(x[0] for x in v):.1%})  drawdown {a[1]:.0%} (worst {max(x[1] for x in v):.0%})  "
                      f"win {a[2]:.0%}  avg win {a[3]:+.0f}%  avg loss {a[4]:+.0f}%  worst trade {min(x[5] for x in v):+.0f}%  trades/yr {a[6]:.0f}")
