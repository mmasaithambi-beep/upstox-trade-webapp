"""Market data. Every function returns real data or raises/returns None; nothing is filled in."""
import gzip, json, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from statistics import median
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
UA = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
UPSTOX = "https://api.upstox.com"
_cache = {}


def _get(url, raw=False):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
                body = r.read()
            return body if raw else json.loads(body)
        except Exception:
            if attempt == 2:
                raise
            time.sleep(1 + attempt)


def cached(key, ttl, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = fn()
    _cache[key] = (time.time(), val)
    return val


def day(ts=None):
    return datetime.fromtimestamp(ts if ts is not None else time.time(), IST).date()


def _bars(rows):
    out = [dict(zip("tohlcv", [int(datetime.fromisoformat(r[0]).timestamp()), *r[1:6]]), oi=r[6]) for r in rows]
    return sorted(out, key=lambda b: b["t"])


def completed(bars, secs, now=None):
    """Drop the bar still forming, so signals never use a price that can change."""
    now = now or time.time()
    return [b for b in bars if b["t"] + secs <= now]


def upstox(key, unit, n, days_back):
    """History plus today's session."""
    k, today = urllib.parse.quote(key, safe=""), day()
    base = f"{UPSTOX}/v3/historical-candle"
    hist = cached((key, unit, n, days_back, today), 6 * 3600, lambda: _bars(_get(
        f"{base}/{k}/{unit}/{n}/{today}/{today - timedelta(days=days_back)}")["data"]["candles"])) if days_back else []
    live = _bars(_get(f"{base}/intraday/{k}/{unit}/{n}")["data"]["candles"])
    return sorted({b["t"]: b for b in hist + live}.values(), key=lambda b: b["t"])


def yahoo(symbol, interval, rng):
    r = _get(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
             f"?interval={interval}&range={rng}")["chart"]["result"][0]
    q = r["indicators"]["quote"][0]
    return [dict(t=t, o=o, h=h, l=l, c=c, v=v or 0, oi=0)
            for t, o, h, l, c, v in zip(r["timestamp"], q["open"], q["high"], q["low"], q["close"], q["volume"])
            if None not in (o, h, l, c)]


def vix():
    b = upstox("NSE_INDEX|India VIX", "days", 1, 10)
    return b[-1]["c"] if b else None


def session(exch):
    """(open, close) epoch seconds for today, or None on a holiday/weekend."""
    def load():
        rows = _get(f"{UPSTOX}/v2/market/timings/{day()}").get("data") or []
        return {r["exchange"]: (r["start_time"] / 1000, r["end_time"] / 1000) for r in rows}
    return cached(("timings", day()), 6 * 3600, load).get(exch)


def _instruments(exch):
    def load():
        rows = json.loads(gzip.decompress(_get(
            f"https://assets.upstox.com/market-quote/instruments/exchange/{exch}.json.gz", raw=True)))
        keep = ("CE", "PE", "FUT")
        return [r for r in rows if r.get("instrument_type") in keep
                and r.get("underlying_symbol") in ("NIFTY", "BANKNIFTY", "SENSEX")]
    return cached(("inst", exch, day()), 12 * 3600, load)


def near_future(exch, und):
    futs = [i for i in _instruments(exch) if i["instrument_type"] == "FUT"
            and i["underlying_symbol"] == und and i["expiry"] / 1000 > time.time()]
    return min(futs, key=lambda i: i["expiry"]) if futs else None


def option_chain(exch, und, spot, width=6):
    """Strikes around spot, nearest expiry after today. OI and price come from public candles."""
    opts = [i for i in _instruments(exch) if i["instrument_type"] != "FUT"
            and i["underlying_symbol"] == und and day(i["expiry"] / 1000) > day()]
    if not opts:
        return None
    exp = min(i["expiry"] for i in opts)
    opts = [i for i in opts if i["expiry"] == exp]
    strikes = sorted({i["strike_price"] for i in opts})
    atm = min(range(len(strikes)), key=lambda n: abs(strikes[n] - spot))
    band = set(strikes[max(0, atm - width):atm + width + 1])
    opts = [i for i in opts if i["strike_price"] in band]

    def one(i):
        try:
            b = upstox(i["instrument_key"], "days", 1, 7)
        except Exception:
            return None
        if not b:
            return None
        prev = [x for x in b if day(x["t"]) < day(b[-1]["t"])]
        return dict(k=i["strike_price"], type=i["instrument_type"], ltp=b[-1]["c"], oi=b[-1]["oi"], vol=b[-1]["v"],
                    doi=b[-1]["oi"] - prev[-1]["oi"] if prev else None, day=str(day(b[-1]["t"])))
    with ThreadPoolExecutor(6) as ex:
        rows = [r for r in ex.map(one, opts) if r]
    if len(rows) < 0.8 * len(opts) or len({r["day"] for r in rows}) != 1:
        return None                       # partial or mixed-date chain would distort PCR and max pain
    return dict(expiry=exp / 1000, asof=rows[0]["day"], rows=rows)


def load(name, a):
    """All frames for one asset. d/h1/m15 drive signals; m1 prices the tradable instrument."""
    now = time.time()
    if "yahoo" in a:
        s = a["yahoo"]
        d, h1, m15 = yahoo(s, "1d", "1y"), yahoo(s, "1h", "1mo"), yahoo(s, "15m", "5d")
        m1 = yahoo(s, "1m", "5d")
        d = completed(d, 86400)
        return dict(d=d, h1=completed(h1, 3600), m15=completed(m15, 900), m1=m1, open=True, close=None,
                    vol=[b for b in d], vol_kind="daily", turnover=median(b["v"] for b in d[-20:]), chain=None)
    with ThreadPoolExecutor(6) as ex:
        fut = near_future(a["file"], a["und"])
        jobs = [ex.submit(upstox, a["index"], "days", 1, 365), ex.submit(upstox, a["index"], "hours", 1, 60),
                ex.submit(upstox, a["index"], "minutes", 15, 25), ex.submit(upstox, a["trade"], "minutes", 1, 5),
                ex.submit(upstox, a["trade"], "days", 1, 40)]
        fv = ex.submit(upstox, fut["instrument_key"], "minutes", 15, 25) if fut else None
        d, h1, m15, m1, td = [j.result() for j in jobs]
        fv = completed(fv.result(), 900) if fv else None
    s = session(a["exch"])
    # The post-close index print is not a tradable bar; keep regular-session bars only.
    reg = lambda b: (datetime.fromtimestamp(b["t"], IST).hour, datetime.fromtimestamp(b["t"], IST).minute) < (15, 30)
    is_open = bool(s and s[0] <= now < s[1])
    if s and now < s[1]:
        d = [b for b in d if day(b["t"]) < day()]
        td = [b for b in td if day(b["t"]) < day()]
    try:
        chain = option_chain(a["file"], a["und"], m15[-1]["c"])
    except Exception:
        chain = None
    return dict(d=d, h1=completed([b for b in h1 if reg(b)], 3600), m15=completed([b for b in m15 if reg(b)], 900),
                m1=m1, open=is_open, close=s[1] if s else None, vol=[b for b in fv if reg(b)] if fv else None,
                vol_kind="futures 15m", turnover=median([b["v"] * b["c"] for b in td[-20:]] or [0]),
                chain=chain)
