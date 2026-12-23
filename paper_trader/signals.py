"""Indicators, the 0-100 long-only confidence score, and the hard gates."""
import math, time
from datetime import datetime
from . import config as C
from .feeds import IST, day


def ema(xs, n):
    k, e, out = 2 / (n + 1), xs[0], []
    for x in xs:
        e = x * k + e * (1 - k)
        out.append(e)
    return out


def _wilder(xs, n):
    e = sum(xs[:n]) / n
    out = [e]
    for x in xs[n:]:
        e = (e * (n - 1) + x) / n
        out.append(e)
    return out


def rsi(xs, n=14):
    d = [b - a for a, b in zip(xs, xs[1:])]
    up, dn = _wilder([max(x, 0) for x in d], n)[-1], _wilder([max(-x, 0) for x in d], n)[-1]
    return 50.0 if up == dn == 0 else 100.0 if dn == 0 else 100 - 100 / (1 + up / dn)


def _tr(b):
    return [max(y["h"] - y["l"], abs(y["h"] - x["c"]), abs(y["l"] - x["c"])) for x, y in zip(b, b[1:])]


def atr(b, n=14):
    return _wilder(_tr(b), n)[-1]


def adx(b, n=14):
    pdm, ndm = [], []
    for x, y in zip(b, b[1:]):
        u, d = y["h"] - x["h"], x["l"] - y["l"]
        pdm.append(u if u > d and u > 0 else 0)
        ndm.append(d if d > u and d > 0 else 0)
    dx = []
    for t, p, m in zip(_wilder(_tr(b), n), _wilder(pdm, n), _wilder(ndm, n)):
        dx.append(100 * abs(p - m) / (p + m) if t and p + m else 0)
    return _wilder(dx, n)[-1]


def macd_hist(xs):
    m = [a - b for a, b in zip(ema(xs, 12), ema(xs, 26))]
    return [a - b for a, b in zip(m, ema(m, 9))]


def trend(bars):
    c = [b["c"] for b in bars]
    f, s = ema(c, 20)[-1], ema(c, 50)[-1]
    return "up" if c[-1] > f > s else "down" if c[-1] < f < s else "mixed"


def swing_levels(bars, px, k=3):
    """Nearest confirmed swing high above and swing low below."""
    hi = [b["h"] for i, b in enumerate(bars[k:-k], k) if b["h"] == max(x["h"] for x in bars[i - k:i + k + 1])]
    lo = [b["l"] for i, b in enumerate(bars[k:-k], k) if b["l"] == min(x["l"] for x in bars[i - k:i + k + 1])]
    return max((x for x in lo if x < px), default=None), min((x for x in hi if x > px), default=None)


def _iv(price, f, k, t, call):
    N = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
    lo, hi = 0.01, 3.0
    for _ in range(60):
        v = (lo + hi) / 2
        d1 = (math.log(f / k) + v * v * t / 2) / (v * math.sqrt(t))
        d2 = d1 - v * math.sqrt(t)
        p = f * N(d1) - k * N(d2) if call else k * N(-d2) - f * N(-d1)
        lo, hi = (v, hi) if p < price else (lo, v)
    return v


def options_view(ch, spot, now=None):
    if not ch:
        return None
    ce = {r["k"]: r for r in ch["rows"] if r["type"] == "CE"}
    pe = {r["k"]: r for r in ch["rows"] if r["type"] == "PE"}
    both = sorted(set(ce) & set(pe))
    coi, poi = sum(r["oi"] for r in ce.values()), sum(r["oi"] for r in pe.values())
    if not both or not coi:
        return None
    pain = min(both, key=lambda s: sum(r["oi"] * max(0, s - k) for k, r in ce.items())
               + sum(r["oi"] * max(0, k - s) for k, r in pe.items()))
    atm = min(both, key=lambda k: abs(k - spot))
    fwd = atm + ce[atm]["ltp"] - pe[atm]["ltp"]            # put-call parity, rates ignored
    # Prices are as of the chain's date; after hours, measure time from that day's close.
    asof = datetime.fromisoformat(ch["asof"]).replace(hour=15, minute=30, tzinfo=IST).timestamp()
    t = max(ch["expiry"] - min(now or time.time(), asof), 3600) / (365 * 86400)
    dc = [r["doi"] for r in ce.values()]
    dp = [r["doi"] for r in pe.values()]
    known = None not in dc + dp
    return dict(expiry=str(day(ch["expiry"])), asof=ch["asof"], pcr=poi / coi, max_pain=pain, atm=atm,
                atm_iv=_iv(ce[atm]["ltp"], fwd, atm, t, True), straddle_pct=(ce[atm]["ltp"] + pe[atm]["ltp"]) / spot,
                call_wall=max(ce, key=lambda k: ce[k]["oi"]), put_wall=max(pe, key=lambda k: pe[k]["oi"]),
                call_doi=sum(dc) if known else None, put_doi=sum(dp) if known else None, strikes=len(both))


def rel_volume(f):
    v = f["vol"]
    if not v:
        return None
    if f["vol_kind"] == "daily":
        base = [b["v"] for b in v[-21:-1]]
    else:                                                  # same time-of-day slot on earlier days
        slot = lambda b: (b["t"] + 19800) % 86400
        base = [b["v"] for b in v[:-1] if slot(b) == slot(v[-1])][-10:]
    base = [x for x in base if x > 0]
    return v[-1]["v"] / (sum(base) / len(base)) if len(base) >= 5 and v[-1]["v"] > 0 else None


def score(f):
    """Returns (view, parts). Each part: points earned, points possible with available data, and why."""
    d, h1, m15 = f["d"], f["h1"], f["m15"]
    if len(d) < 60 or len(h1) < 60 or len(m15) < 60:
        raise ValueError("not enough history")
    W, c15, c1 = C.WEIGHTS, [b["c"] for b in m15], [b["c"] for b in h1]
    px, tf = c15[-1], {"1D": trend(d), "1H": trend(h1), "15m": trend(m15)}
    a1, r1, r15 = atr(h1), rsi(c1), rsi(c15)
    mh, mh1 = macd_hist(c15), macd_hist(c1)
    sup, res = swing_levels(h1[-120:], px)
    hi20 = max(b["h"] for b in m15[-21:-1])
    prev = [b for b in d if day(b["t"]) < day(m15[-1]["t"])][-1]
    rv, ov = rel_volume(f), options_view(f["chain"], px)
    P = {}

    def part(name, items, avail=True):
        P[name] = dict(pts=sum(p for ok, p, _ in items if ok) if avail else 0, of=W[name], available=avail,
                       why=[w for ok, _, w in items if ok] if avail else ["no data source"])
    part("trend", [(tf["1D"] == "up", 10, "daily uptrend"), (tf["1H"] == "up", 8, "1H uptrend"),
                   (tf["15m"] == "up", 7, "15m uptrend")])
    part("momentum", [(50 < r1 < 70, 6, f"1H RSI {r1:.0f}"), (50 < r15 < 72, 4, f"15m RSI {r15:.0f}"),
                      (mh1[-1] > 0, 5, "1H MACD positive"), (mh[-1] > mh[-2] and mh[-1] > 0, 5, "15m MACD rising")])
    vb = f["vol"][-1] if f["vol"] else None
    vup = bool(vb and vb["c"] > vb["o"])
    part("volume", [(rv is not None and rv >= 1.2 and vup, 10, f"rising on {rv or 0:.1f}x volume"),
                    (rv is not None and rv >= 1.8 and vup, 5, "unusual volume")], rv is not None)
    part("structure", [(px > hi20, 7, "above 20-bar high"), (px > prev["h"], 6, "above previous-day high"),
                       (res is None or res - px >= 2 * a1, 7, "room to resistance")])
    if ov:
        doi = ov["put_doi"] is not None
        part("options", [(0.9 <= ov["pcr"] <= 1.6, 4, f"PCR {ov['pcr']:.2f}"),
                         (doi and ov["put_doi"] > max(ov["call_doi"], 0), 5, "put OI building faster than call OI"),
                         (ov["call_wall"] > px * 1.005, 3, "room below call wall"),
                         (px > ov["max_pain"], 3, "above max pain")])
    else:
        part("options", [], False)
    part("order_book", [], False)
    move = (m15[-1]["c"] / m15[-2]["c"] - 1)
    # After hours show the official close (which can differ from the last 15m bar), not the signal price.
    last = d[-1]["c"] if not f["open"] and day(d[-1]["t"]) == day(m15[-1]["t"]) else px
    flags = []
    if rv and rv >= 1.8:
        flags.append(f"unusual volume {rv:.1f}x ({f['vol_kind']})")
    if px > hi20:
        flags.append("15m breakout")
    if px < min(b["l"] for b in m15[-21:-1]):
        flags.append("15m breakdown")
    if r1 < 30 or r1 > 70:
        flags.append(f"1H RSI {'oversold' if r1 < 30 else 'overbought'}: possible reversal")
    view = dict(price=px, last=last, bar_t=m15[-1]["t"], trends=tf, rsi_1h=r1, rsi_15m=r15, adx_1h=adx(h1), atr_1h_pct=a1 / px,
                support=sup, resistance=res, rel_volume=rv, vol_kind=f["vol_kind"], options=ov, move_15m=move,
                chg_day=last / prev["c"] - 1, flags=flags, spark=[b["c"] for b in m15[-60:]])
    return view, P


def net_rr(stop_pct, cost, notional):
    rt = 2 * (cost["pct"] + cost["slip"]) + 2 * cost["flat"] / max(notional, 1)
    return (stop_pct * C.TARGET_R - rt) / (stop_pct + rt)


def gates(a, f, view, parts, vix, now=None):
    """Hard vetoes. A high score cannot override any of these."""
    now, g = now or time.time(), []
    total = sum(p["pts"] for p in parts.values())
    if total <= C.MIN_SCORE:
        g.append(f"score {total} not above {C.MIN_SCORE}")
    conf = sum(p["pts"] >= C.CONFLUENCE_FRAC * p["of"] for p in parts.values())
    if conf < C.MIN_CONFLUENCE:
        g.append(f"only {conf} of {C.MIN_CONFLUENCE} required categories agree")
    if not f["open"]:
        g.append("market closed")
    elif f["close"] and f["close"] - now < C.NO_ENTRY_BEFORE_CLOSE_S:
        g.append("too close to market close")
    age = now - f["m1"][-1]["t"] if f["m1"] else 1e9
    if f["open"] and age > C.MAX_DATA_AGE_S:
        g.append(f"price is {age / 60:.0f} min old")
    if f["open"] and now - view["bar_t"] > 900 + 1200:
        g.append("signal bar is stale")
    if view["trends"]["1D"] == "down":
        g.append("daily downtrend (long-only)")
    if view["adx_1h"] < C.MIN_ADX:
        g.append(f"no clear direction (ADX {view['adx_1h']:.0f})")
    if a["exch"] and vix is None:
        g.append("India VIX unavailable")
    elif a["exch"] and vix > C.MAX_VIX:
        g.append(f"India VIX {vix:.1f} too high")
    if f["turnover"] is not None and f["turnover"] < C.MIN_TURNOVER:
        g.append(f"{a['trade_name']} too thinly traded")
    if C.STOP_ATR_MULT * view["atr_1h_pct"] > C.MAX_STOP_PCT - a["cost"]["slip"]:
        g.append("volatility needs a stop wider than 5%")
    return total, g


def stop_pct(view):
    return max(C.MIN_STOP_PCT, C.STOP_ATR_MULT * view["atr_1h_pct"])
