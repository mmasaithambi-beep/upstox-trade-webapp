"""Simulated account: sizing, fills, exits, circuit breakers, append-only journal."""
import json, os, time
from datetime import datetime
from . import config as C
from .feeds import IST, day
from .signals import net_rr


class Account:
    def __init__(self, folder):
        self.dir = folder
        os.makedirs(folder, exist_ok=True)
        self.path = os.path.join(folder, "account.json")
        if os.path.exists(self.path):
            with open(self.path) as fh:
                self.s = json.load(fh)
        else:
            self.s = dict(cash=C.STARTING_CAPITAL, start=C.STARTING_CAPITAL, peak=C.STARTING_CAPITAL,
                          position=None, trades=[], equity=[], seen={}, day=None, day_equity=C.STARTING_CAPITAL)

    def save(self):
        write_json(self.path, self.s)

    def log(self, kind, **kw):
        row = dict(time=datetime.now(IST).isoformat(timespec="seconds"), kind=kind, **kw)
        with open(os.path.join(self.dir, "journal.jsonl"), "a") as fh:
            fh.write(json.dumps(row) + "\n")
        return row

    def equity(self):
        p = self.s["position"]
        return self.s["cash"] + (p["qty"] * p["mark"] if p else 0)

    def roll(self, now=None):
        """At the first check of an IST day, reset the daily-loss baseline to the last recorded equity."""
        now, e = now or time.time(), self.equity()
        if self.s["day"] != str(day(now)):
            last = self.s["equity"][-1][1] if self.s["equity"] else e
            self.s.update(day=str(day(now)), day_equity=last)

    def mark(self, now=None):
        self.roll(now)
        now, e = now or time.time(), self.equity()
        self.s["peak"] = max(self.s["peak"], e)
        self.s["equity"].append([int(now), round(e, 2)])

    def breakers(self, now=None):
        s, e, g = self.s, self.equity(), []
        if s["position"]:
            g.append("a position is already open")
        if e <= s["peak"] * (1 - C.MAX_DRAWDOWN):
            g.append("max drawdown reached: halted")
        if e <= s["day_equity"] * (1 - C.DAILY_LOSS_LIMIT):
            g.append("daily loss limit reached")
        run = 0
        for t in reversed(s["trades"]):
            if t["pnl"] >= 0 or str(day(t["exit_t"])) != str(day(now)):
                break
            run += 1
        if run >= C.MAX_CONSECUTIVE_LOSSES:
            g.append(f"{run} losses in a row today")
        return g

    def size(self, price, stop_pct, cost, whole):
        """Risk- and allocation-limited quantity. After a loss, exposure may not exceed the last trade's."""
        e = self.equity()
        notional = min(e * C.RISK_PER_TRADE / (stop_pct + 2 * (cost["pct"] + cost["slip"])), e * C.MAX_ALLOCATION)
        if self.s["trades"] and self.s["trades"][-1]["pnl"] < 0:
            notional = min(notional, self.s["trades"][-1]["notional"])
        q = notional / price
        return int(q) if whole else int(q * 1000) / 1000

    def enter(self, name, a, price, stop_pct, total, parts, now=None):
        """Returns None on success, otherwise the reason it was refused."""
        now, cost = now or time.time(), a["cost"]
        if self.breakers(now):
            return "; ".join(self.breakers(now))
        fill = price * (1 + cost["slip"])
        qty = self.size(fill, stop_pct, cost, bool(a["exch"]))
        if qty <= 0:
            return "size rounds to zero"
        if stop_pct + cost["slip"] > C.MAX_STOP_PCT:
            return "stop would exceed 5%"
        rr = net_rr(stop_pct, cost, qty * fill)
        if rr < C.MIN_NET_RR:
            return f"reward:risk after costs is {rr:.2f}, below {C.MIN_NET_RR}"
        fee = qty * fill * cost["pct"] + cost["flat"]
        if qty * fill + fee > self.s["cash"]:
            return "not enough cash"
        self.s["cash"] -= qty * fill + fee
        self.s["position"] = dict(asset=name, symbol=a["trade_name"], qty=qty, entry=fill, entry_t=now, mark=price,
                                  stop=fill * (1 - stop_pct), init_stop=fill * (1 - stop_pct),
                                  target=fill * (1 + stop_pct * C.TARGET_R), entry_fee=fee, notional=qty * fill,
                                  checked_t=now, score=total, why=[w for p in parts.values() if p["available"] for w in p["why"]])
        self.log("ENTRY", **self.s["position"])

    def manage(self, a, bars, now=None):
        """Replay 1-minute bars since the last check. If a bar touches stop and target, the stop is assumed."""
        p, now = self.s["position"], now or time.time()
        for b in bars:
            # Skip bars that began before entry or were already processed; the forming bar is rechecked later.
            if b["t"] < p["entry_t"] or b["t"] + 60 <= p["checked_t"]:
                continue
            p["mark"] = b["c"]
            if b["l"] <= p["stop"]:
                return self._exit(a, min(p["stop"], b["o"]), b["t"],
                                  "stop loss" if p["stop"] == p["init_stop"] else "breakeven stop")
            if b["h"] >= p["target"]:
                return self._exit(a, p["target"], b["t"], "target")
            if b["h"] >= p["entry"] + (p["entry"] - p["init_stop"]) and b["t"] + 60 <= now:
                c = a["cost"]
                p["stop"] = max(p["stop"], p["entry"] * (1 + 2 * c["pct"] + c["slip"]) + 2 * c["flat"] / p["qty"])
            if b["t"] - p["entry_t"] > C.MAX_HOLD_DAYS * 86400:
                return self._exit(a, b["c"], b["t"], "time limit")
        p["checked_t"] = now

    def _exit(self, a, price, t, reason):
        p, c = self.s["position"], a["cost"]
        fill = price * (1 - c["slip"])
        fee = p["qty"] * fill * c["pct"] + c["flat"]
        self.s["cash"] += p["qty"] * fill - fee
        pnl = p["qty"] * (fill - p["entry"]) - fee - p["entry_fee"]
        tr = dict(asset=p["asset"], symbol=p["symbol"], qty=p["qty"], entry=p["entry"], entry_t=p["entry_t"], exit=fill,
                  exit_t=t, reason=reason, pnl=pnl, pnl_pct=pnl / p["notional"], notional=p["notional"],
                  fees=fee + p["entry_fee"], score=p["score"], result="WIN" if pnl > 0 else "LOSS")
        self.s["trades"].append(tr)
        self.s["position"] = None
        self.log("EXIT", **tr)
        return tr

    def stats(self):
        t, e = self.s["trades"], self.equity()
        w, l = [x["pnl"] for x in t if x["pnl"] > 0], [x["pnl"] for x in t if x["pnl"] <= 0]
        peak, dd = self.s["start"], 0.0
        for _, x in self.s["equity"]:
            peak = max(peak, x)
            dd = max(dd, 1 - x / peak)
        p = self.s["position"]
        return dict(equity=e, cash=self.s["cash"], start=self.s["start"], total_return=e / self.s["start"] - 1,
                    unrealized=p["qty"] * (p["mark"] - p["entry"]) - p["entry_fee"] if p else 0.0,
                    realized=sum(w) + sum(l), trades=len(t), wins=len(w), losses=len(l),
                    win_rate=len(w) / len(t) if t else None, profit_factor=sum(w) / -sum(l) if l and sum(l) else None,
                    max_drawdown=dd)


def write_json(path, obj):
    with open(path + ".tmp", "w") as fh:
        json.dump(obj, fh, indent=1)
    os.replace(path + ".tmp", path)
