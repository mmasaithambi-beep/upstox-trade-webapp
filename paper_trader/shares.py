"""Paper trading of the monthly 10-share method. Simulation only: nothing here can place an order.

python3 -m paper_trader.shares              # process every trading day since the last run, then write a report
python3 -m paper_trader.shares replay DIR   # run the same engine over a folder made by tools/fetch_cash.py

Every 21 trading days: from the 200 most-traded NSE shares of the past six months, rank by (6-month + 12-month return) /
volatility. Hold 10; keep a holding while it stays in the top 20. Decide at one close, fill at the next trading day's
official close. A close 20% below the buying price is sold at the next close; that cash waits for the next review. Running late gives the same trades as running every day, because only NSE's end-of-day files are used.
"""
import csv, glob, gzip, io, json, os, sys, time, urllib.error, urllib.parse, urllib.request, zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from statistics import median, stdev
from . import feeds, nse_mcp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA, CACHE = os.path.join(ROOT, "paper_data", "shares"), os.path.join(ROOT, ".cache", "nse")
START_CASH, HOLD, EVERY, POOL = 100_000.0, 10, 21, 200
STOP = ("cost", 0.20)                                    # sell once a close is 20% below the buying price (owner's choice)
SLIP = 0.001                                              # paid on both sides, on top of the official close
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/130 Safari/537.36"}
SPLITS = sorted({a / b for b in range(2, 11) for a in range(1, b)} | {1 / 20, 2 / 15})


def charges(value, side):
    """Upstox delivery trade: INR 20 brokerage, STT 0.1%, exchange, SEBI, stamp, GST; INR 20 + GST depository fee on sales."""
    brok, exch = 20.0, value * 0.0000307
    return brok + exch + 0.18 * (brok + exch) + value * 0.001 + (value * 0.00015 if side == "BUY" else 23.6)


# ---------- NSE end-of-day files ----------
def fetch(d, folder):
    path = os.path.join(folder, f"{d}.csv.gz")
    if os.path.exists(path):
        return True
    url = f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"
    for k in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                raw = r.read()
            break
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return False                              # not issued yet
            if k == 3:
                raise
        except OSError:
            if k == 3:
                raise
        time.sleep(2 ** k)
    z = zipfile.ZipFile(io.BytesIO(raw))
    rows = [[r[c] for c in ("TckrSymb", "ISIN", "OpnPric", "HghPric", "LwPric", "ClsPric", "PrvsClsgPric", "TtlTrfVal")]
            for r in csv.DictReader(io.TextIOWrapper(z.open(z.namelist()[0]), "utf-8")) if r["SctySrs"].strip() in ("EQ", "BE")]
    if len(rows) < 500:
        raise ValueError(f"{d}: only {len(rows)} shares in the NSE file")
    with gzip.open(path + ".tmp", "wt") as fh:
        csv.writer(fh).writerows(rows)
    os.replace(path + ".tmp", path)
    return True


def read(path):
    out = []
    with gzip.open(path, "rt") as fh:
        for x in csv.reader(fh):
            try:
                o, h, l, c, t = (float(x[k]) for k in (2, 3, 4, 5, 7))
            except ValueError:
                continue
            if c > 0 and o > 0:
                out.append((x[0], x[1], o, h, l, c, t))
    return out


class Splits:
    """A 20% crash looks exactly like a 1:4 bonus in NSE's price file, so ask NSE's own list of bonuses and splits.

    NSE lists them under the current symbol only. If it shows none, Yahoo's bonus-adjusted close is asked too, which helps for
    shares renamed since. If neither shows a bonus, it was a crash."""

    def __init__(self, path=os.path.join(os.path.dirname(CACHE), "splits.json")):
        self.path, self.nse = path, nse_mcp.Client()
        self.d = json.load(open(path)) if os.path.exists(path) else {}

    def _keep(self, key, v):
        self.d[key] = v
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        json.dump(self.d, open(self.path, "w"))
        return v

    def factor(self, sym, day, before):                   # official factor with an ex-date after `before`, up to `day`
        key = f"nse {sym} {day}"
        if key in self.d:
            return self.d[key]
        return self._keep(key, self.nse.factor(sym, date.fromisoformat(str(before)) + timedelta(days=1), day))

    def yahoo(self, sym, day):
        key = f"{sym} {day}"
        if self.d.get(key) is not None:
            return self.d[key]
        t = int(datetime.fromisoformat(f"{day}T00:00:00+05:30").timestamp())
        try:
            r = feeds._get(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}.NS?interval=1d&period1={t - 12 * 86400}&period2={t + 86400}")["chart"]["result"][0]
        except OSError:
            return None
        b = [(str(feeds.day(x)), c) for x, c in zip(r.get("timestamp", []), r["indicators"]["quote"][0].get("close", [])) if c]
        return self._keep(key, b[-1][1] / b[-2][1]) if len(b) > 1 and b[-1][0] == str(day) else None

    def __call__(self, sym, day, before, q, change):
        if self.factor(sym, day, before) < 1:
            return True
        y = self.yahoo(sym, day)
        return y is not None and abs(y / (change / q) - 1) < abs(y / change - 1)


class Market:
    """Prices so far, joined across symbol and ISIN changes. close = adjusted; factor = product of splits and bonuses."""

    def __init__(self, confirm=None):
        self.confirm, self.held = confirm, set()
        self.i, self.days, self.isin, self.name = -1, [], {}, {}
        self.adj, self.raw, self.fac, self.turn, self.last = defaultdict(dict), {}, {}, defaultdict(dict), {}
        self.symbol, self.funds = {}, set()

    def add(self, day, rows):
        self.i += 1
        i = self.i
        self.days.append(str(day))
        self.today = {}
        for sym, isin, o, h, l, c, t in rows:
            k = (self.isin.get(isin) if isin else None) or self.name.get(sym)
            if k is None or (k != sym and self.last.get(k) == i):
                k = sym
            if isin:
                self.isin[isin] = k
            self.name[sym] = k
            self.symbol[k] = sym
            if isin.startswith("INF"):                    # exchange-traded funds are not shares
                self.funds.add(k)
            j, f = self.last.get(k), 1.0
            if j is not None and i - j < 260:
                p, f, hit = self.raw[k], self.fac[k], False
                if o / p < 0.82:
                    q = min(SPLITS, key=lambda z: abs(o / p / z - 1))
                    if abs(o / p / q - 1) < 0.06 and abs(c / p / q - 1) < (0.06 if q > 0.6 else 0.21):
                        ask = self.confirm and q > 0.6 and (t > 2e8 or k in self.held)
                        hit = not ask or self.confirm(sym, day, self.days[j], q, c / p)
                        f *= q if hit else 1
                if not hit and k in self.held and self.confirm and o / p < 0.95:
                    f *= self.confirm.factor(sym, day, self.days[j])     # small bonuses (1:10 and so on) in shares we own
            self.raw[k], self.fac[k], self.last[k] = c, f, i
            self.adj[k][i], self.turn[k][i] = c / f, t
            self.today[k] = (c, f, h > l)

    def rank(self, max_price):
        i, liq = self.i, []
        for k in self.today:
            a = self.adj[k]
            if k in self.funds or not (i - 252 in a and i - 126 in a and i - 21 in a):
                continue
            t = [self.turn[k][j] for j in range(i - 125, i + 1, 5) if j in self.turn[k]]
            if len(t) >= 24:
                liq.append((median(t), k))
        sc = {}
        for _, k in sorted(liq, reverse=True)[:POOL]:
            a = self.adj[k]
            p = [a[j] for j in range(i - 252, i + 1, 3) if j in a]
            if len(p) >= 75 and self.raw[k] <= max_price:
                sc[k] = (a[i] / a[i - 252] + a[i] / a[i - 126] - 2) / stdev([y / x - 1 for x, y in zip(p, p[1:])])
        return sorted(sc, key=lambda k: -sc[k]), sc


# ---------- account ----------
def fresh():
    return dict(cash=START_CASH, positions={}, sell=[], buy=[], last_day=None, next_in=0, charges=0.0, equity=[])


def step(s, m, log, stop=None):
    """Advance the account by the market's newest day. Fills use orders decided on an earlier day only."""
    day = m.days[-1]
    for k, p in s["positions"].items():
        if k not in m.today:
            p["missing"] += 1
            continue
        c, f, _ = m.today[k]
        if abs(f / p["factor"] - 1) > 1e-9:               # split or bonus: more shares, lower price
            q = p["qty"] * p["factor"] / f
            log.append(dict(day=day, event="SPLIT/BONUS", symbol=m.symbol[k], qty=int(q + 1e-6), before=p["qty"]))
            s["cash"] += (q - int(q + 1e-6)) * c
            p["cost"] *= f / p["factor"]
            p["qty"], p["factor"] = int(q + 1e-6), f
        p["price"], p["missing"], p["symbol"] = c, 0, m.symbol[k]

    def ok(k):                                            # traded today, and not locked at one price
        return k in m.today and m.today[k][2]
    for k in [k for k in s["sell"] if ok(k)]:
        p = s["positions"].pop(k)
        px = m.today[k][0] * (1 - SLIP)
        fee = charges(px * p["qty"], "SELL")
        s["cash"] += px * p["qty"] - fee
        s["charges"] += fee
        pnl = (px - p["cost"]) * p["qty"] - fee - p["fee"]
        log.append(dict(day=day, event="SELL", symbol=p["symbol"], qty=p["qty"], price=round(px, 2), charges=round(fee, 2), profit=round(pnl, 2),
                        percent=round(100 * pnl / (p["cost"] * p["qty"]), 1), bought=p["bought"]))
        s["sell"].remove(k)
    equity = s["cash"] + value(s)
    for b in list(s["buy"]):
        k = b["key"]
        b["tries"] += 1
        if ok(k) and len(s["positions"]) < HOLD:
            px = m.today[k][0] * (1 + SLIP)
            q = int(min(equity / HOLD, s["cash"] - 50) / (px * 1.0015))
            while q > 0 and q * px + charges(q * px, "BUY") > s["cash"]:
                q -= 1
            if q > 0 and q * px >= equity / HOLD / 4:     # smaller orders lose too much to fixed charges
                fee = charges(q * px, "BUY")
                s["cash"] -= q * px + fee
                s["charges"] += fee
                s["positions"][k] = dict(symbol=m.symbol[k], qty=q, cost=px, fee=fee, price=m.today[k][0], factor=m.today[k][1], bought=day, missing=0)
                log.append(dict(day=day, event="BUY", symbol=m.symbol[k], qty=q, price=round(px, 2), charges=round(fee, 2)))
                s["buy"].remove(b)
                continue
        if b["tries"] >= 5:
            log.append(dict(day=day, event="BUY DROPPED", symbol=b["symbol"], why="not tradable, or not enough cash, within 5 days"))
            s["buy"].remove(b)
    if s["next_in"] <= 0:
        equity = s["cash"] + value(s)
        order, sc = m.rank(equity / HOLD)
        if len(order) >= HOLD:
            keep = [k for k in s["positions"] if k in order[:HOLD * 2]][:HOLD]
            want = (keep + [k for k in order if k not in keep])[:HOLD]
            s["sell"] = [k for k in s["positions"] if k not in want]
            s["buy"] = [dict(key=k, symbol=m.symbol[k], tries=0) for k in want if k not in s["positions"]]
            log.append(dict(day=day, event="DECISION", keep=[m.symbol[k] for k in keep], sell=[m.symbol[k] for k in s["sell"]], buy=[b["symbol"] for b in s["buy"]],
                            top=[[m.symbol[k], round(sc[k], 1), order.index(k) + 1] for k in order[:HOLD * 2]]))
            s["next_in"] = EVERY
    for k, p in s["positions"].items() if stop else ():   # ("cost" or "peak", fraction), sold at the next close
        p["peak"] = max(p.get("peak", 0), p["price"] / p["factor"])
        base = p["cost"] / p["factor"] if stop[0] == "cost" else p["peak"]
        if p["price"] / p["factor"] < base * (1 - stop[1]) and k not in s["sell"]:
            s["sell"].append(k)
            log.append(dict(day=day, event="STOP HIT", symbol=p["symbol"], price=p["price"], bought_at=round(p["cost"], 2)))
    s["next_in"] -= 1
    s["last_day"] = day
    s["equity"].append([day, round(s["cash"] + value(s), 2)])


def rebase(s, m):
    """Keys and split factors count from the first file loaded, which moves between runs: look holdings up by symbol again."""
    new = {k: m.name.get(p["symbol"], k) for k, p in s["positions"].items()}
    s["positions"] = {new[k]: p | dict(factor=m.fac.get(new[k], p["factor"])) for k, p in s["positions"].items()}
    s["sell"] = [new[k] for k in s["sell"]]
    for b in s["buy"]:
        b["key"] = m.name.get(b["symbol"], b["key"])


def value(s):                                             # a share that has not traded for a month is counted at half
    return sum(p["qty"] * p["price"] * (0.5 if p["missing"] > 20 else 1) for p in s["positions"].values())


def report(s, nifty):
    eq = [START_CASH] + [e for _, e in s["equity"]]
    peak = dd = 0
    for e in eq:
        peak = max(peak, e)
        dd = max(dd, 1 - e / peak)
    a, b = date.fromisoformat(s["equity"][0][0]), date.fromisoformat(s["last_day"])
    fd = START_CASH * 1.08 ** ((b - a).days / 365.25)
    L = ["# Paper trading: monthly 10-share method", "", "Simulated money. No real orders are placed.", "", f"Prices as of {s['last_day']} (NSE official close). Started {a}.", "",
         "| | INR |", "|---|---|", f"| Account value | {eq[-1]:,.2f} ({eq[-1] / START_CASH - 1:+.2%}) |", f"| Cash | {s['cash']:,.2f} |", f"| Charges paid | {s['charges']:,.2f} |",
         f"| Largest fall from a peak | {dd:.2%} |", f"| Same money in an 8% deposit | {fd:,.2f} |"]
    if nifty.get(str(a)) and nifty.get(str(b)):
        L.append(f"| Same money in NIFTY 50 | {START_CASH * nifty[str(b)] / nifty[str(a)]:,.2f} |")
    L += ["", "## Holdings", "", "| Share | Qty | Bought | Cost | Stop | Price | Profit |", "|---|---|---|---|---|---|---|"]
    L += [f"| {p['symbol']} | {p['qty']} | {p['bought']} | {p['cost']:,.2f} | {p['cost'] * (1 - STOP[1]):,.2f} | {p['price']:,.2f} | {(p['price'] - p['cost']) * p['qty'] - p['fee']:+,.2f} |" for p in s["positions"].values()] or ["| none | | | | | | |"]
    L += ["", "## Orders waiting for the next close", "", "Sell: " + (", ".join(s["positions"][k]["symbol"] for k in s["sell"]) or "none"),
          "", "Buy: " + (", ".join(b["symbol"] for b in s["buy"]) or "none"), "", f"Next monthly review: after {s['next_in'] + 1} more trading days."]
    return "\n".join(L) + "\n"


def update():
    os.makedirs(CACHE, exist_ok=True)
    os.makedirs(DATA, exist_ok=True)
    path = os.path.join(DATA, "account.json")
    s = json.load(open(path)) if os.path.exists(path) else fresh()
    today = feeds.day()
    since = date.fromisoformat(s["last_day"]) if s["last_day"] else today
    r = feeds._get(f"{feeds.UPSTOX}/v3/historical-candle/NSE_INDEX%7CNifty%2050/days/1/{today}/{since - timedelta(days=430)}")
    nifty = {str(feeds.day(x["t"])): x["c"] for x in feeds._bars(r["data"]["candles"])}
    days = sorted(date.fromisoformat(d) for d in nifty)
    if today not in days and today.weekday() < 5:         # the daily candle appears late; NSE's file decides
        days.append(today)
    with ThreadPoolExecutor(4) as ex:
        got = dict(zip(days, ex.map(lambda d: fetch(d, CACHE), days)))
    gaps = [str(d) for d in days if not got[d] and d != today]
    if gaps:
        raise SystemExit(f"NSE files missing for {gaps}: nothing changed, run again later")
    days = [d for d in days if got[d]]
    if len(days) < 254:
        raise SystemExit("not enough history")
    m, log = Market(Splits()), []
    for d in days:
        m.add(d, read(os.path.join(CACHE, f"{d}.csv.gz")))
        if str(d) == s["last_day"]:
            rebase(s, m)
            m.held = set(s["positions"])
        if (str(d) > s["last_day"]) if s["last_day"] else d == days[-1]:
            step(s, m, log, STOP)
            m.held = set(s["positions"])
    if log or s["positions"]:                             # compare the closes used with NSE's MCP service
        px = {m.symbol[k]: m.today[k][0] for k in list(s["positions"]) + [b["key"] for b in s["buy"]] if k in m.today}
        bad = {k: (px[k], c) for k, (d, c) in nse_mcp.Client().closes(sorted(px)).items() if d == s["last_day"] and k in px and abs(c / px[k] - 1) > 0.001}
        if bad:
            raise SystemExit(f"NSE's file and NSE's MCP service disagree on {bad}: nothing changed")
    return s, log, nifty, path


def replay(folder, start="2011-04-01", end="2099"):
    m, s, log = Market(Splits()), fresh(), []
    for f in sorted(glob.glob(os.path.join(folder, "*.csv.gz"))):
        d = os.path.basename(f)[:10]
        if d >= end:
            break
        m.add(d, read(f))
        if d >= start:
            step(s, m, log, STOP)
    return s, log


def main():
    if len(sys.argv) > 2 and sys.argv[1] == "replay":
        s, log = replay(sys.argv[2], *sys.argv[3:5])
        e = [x for _, x in s["equity"]]
        y = (date.fromisoformat(s["last_day"]) - date.fromisoformat(s["equity"][0][0])).days / 365.25
        pk = dd = 0
        for x in e:
            pk = max(pk, x)
            dd = max(dd, 1 - x / pk)
        t = [x["percent"] for x in log if x["event"] == "SELL"]
        w, l = [x for x in t if x > 0], [x for x in t if x <= 0]
        print(f"{s['equity'][0][0]}..{s['last_day']} final {e[-1]:,.0f}  {(e[-1] / START_CASH) ** (1 / y) - 1:.1%}/yr  total {e[-1] / START_CASH - 1:.1%}  drawdown {dd:.0%}  "
              f"trades {len(t)}  win {len(w) / max(1, len(t)):.0%}  avg win {sum(w) / max(1, len(w)):.0f}%  avg loss {sum(l) / max(1, len(l)):.0f}%  charges {s['charges']:,.0f}")
        return
    s, log, nifty, path = update()
    json.dump(s, open(path + ".tmp", "w"), indent=1)
    os.replace(path + ".tmp", path)
    with open(os.path.join(DATA, "journal.jsonl"), "a") as fh:
        fh.writelines(json.dumps(x) + "\n" for x in log)
    text = report(s, nifty)
    open(os.path.join(DATA, "report.md"), "w").write(text)
    print(text)
    for x in log:
        print(x)


if __name__ == "__main__":
    main()
