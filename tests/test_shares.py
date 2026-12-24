import copy, json, random, unittest
from paper_trader import nse_mcp, shares as P


def rows(day, rng, px, mult=None, skip=()):
    out = []
    for n, k in enumerate(px):
        o = px[k]
        px[k] = c = o * (1 + rng.gauss(0.0002 * (n - 5), 0.015))
        q = (mult or {}).get(k, 1)
        if k not in skip:
            out.append((k, "INE" + k, o * q, max(o, c) * q * 1.001, min(o, c) * q * 0.999, c * q, 1e8 + n))
    return out


class Answer:                                             # stands in for the NSE / Yahoo lookup
    def __init__(self, f):
        self.f = f

    def factor(self, *a):
        return self.f

    def __call__(self, *a):
        return self.f < 1


class Shares(unittest.TestCase):
    def run_days(self, n, split_at=None, restart_at=None, trim=0):
        rng, px, mult = random.Random(1), {f"S{j}": 100.0 + j for j in range(30)}, {}
        m, s, log, held, files = P.Market(), P.fresh(), [], None, []
        for d in range(n):
            if d == split_at:
                held = next(iter(s["positions"]))
                mult[held] = 0.2
            r = rows(d, rng, px, mult)
            files.append(r)
            if d == restart_at:                           # new process, and a price history that starts later
                s = json.loads(json.dumps(s))
                m = P.Market()
                for e in range(trim, d):
                    m.add(f"D{e:04d}", files[e])
                P.rebase(s, m)
            m.add(f"D{d:04d}", r)
            if d >= 253:
                P.step(s, m, log)
        return s, log, held

    def test_fills_only_after_decision_and_cash_never_negative(self):
        s, log, _ = self.run_days(340)
        self.assertEqual(log[0]["event"], "DECISION")
        self.assertGreater(next(x for x in log if x["event"] == "BUY")["day"], log[0]["day"])
        self.assertEqual(len(s["positions"]), P.HOLD)
        self.assertGreaterEqual(s["cash"], 0)
        self.assertTrue(all(isinstance(p["qty"], int) for p in s["positions"].values()))

    def test_books_balance(self):
        s, log, _ = self.run_days(340)
        realised = sum(x["profit"] for x in log if x["event"] == "SELL")
        open_ = sum((p["price"] - p["cost"]) * p["qty"] - p["fee"] for p in s["positions"].values())
        self.assertAlmostEqual(P.START_CASH + realised + open_, s["cash"] + P.value(s), delta=0.5)

    def test_split_keeps_value(self):
        a, _, _ = self.run_days(262)
        b, log, held = self.run_days(262, split_at=260)
        self.assertTrue(any(x["event"] == "SPLIT/BONUS" for x in log))
        self.assertAlmostEqual(a["equity"][-1][1], b["equity"][-1][1], delta=1)

    def test_restart_with_later_history_changes_nothing(self):
        a = self.run_days(330, split_at=258)
        b = self.run_days(330, split_at=258, restart_at=300, trim=20)
        self.assertEqual(a[0]["equity"], b[0]["equity"])
        self.assertEqual(a[1], b[1])

    def test_locked_or_missing_share_is_not_traded(self):
        s, log, _ = self.run_days(254)
        m = P.Market()
        k = s["buy"][0]["key"]
        m.add("D0254", [(k, "INE" + k, 100, 100, 100, 100, 1e8)])
        P.step(s | dict(next_in=9), m, log)
        self.assertFalse(any(x["event"] == "BUY" for x in log))

    def test_stop_sells_at_the_next_close(self):
        def go(fall):
            m, s, log = P.Market(Answer(1.0)), P.fresh() | dict(next_in=99), []
            s["positions"]["A"] = dict(symbol="A", qty=10, cost=100.0, fee=0.0, price=100.0, factor=1.0, bought="D0", missing=0)
            for d, c in enumerate((100, fall, 70)):
                m.add(f"D{d}", [("A", "INEA", c * 1.01, c * 1.02, c * 0.99, c, 3e8)])
                P.step(s, m, log, P.STOP)
            return [(x["event"], x["day"]) for x in log]
        self.assertEqual(go(79), [("STOP HIT", "D1"), ("SELL", "D2")])
        self.assertEqual(go(81), [("STOP HIT", "D2")])

    def test_bonus_or_crash_follows_the_official_answer(self):
        for prices, official, expect in ((80, 0.8, 0.8), (80, 1.0, 1.0), (91, 10 / 11, 10 / 11), (91, 1.0, 1.0)):
            m = P.Market(Answer(official))
            m.held = {"A"}
            for d, c in enumerate((100, prices)):
                m.add(f"D{d}", [("A", "INEA", c, c * 1.01, c * 0.99, c, 1e6)])
            self.assertAlmostEqual(m.fac["A"], expect)

    def test_nse_factor_counts_only_splits_and_bonuses_in_range(self):
        c = nse_mcp.Client()
        acts = [dict(exDate="2025-06-16", actionType=t, adjustmentFactor=f) for t, f in (("BONUS", 0.2), ("SPLIT", 0.5), ("DIVIDEND", 1.0))]
        c.call = lambda tool, **a: dict(symbol=a["symbol"], actions=acts)
        self.assertAlmostEqual(c.factor("X", "2025-06-14", "2025-06-16"), 0.1)
        self.assertEqual(c.factor("X", "2025-06-17", "2025-06-18"), 1.0)

    def test_charges(self):
        self.assertAlmostEqual(P.charges(10_000, "BUY"), 20 + .307 + .18 * 20.307 + 10 + 1.5, places=2)
        self.assertGreater(P.charges(10_000, "SELL"), 50)


if __name__ == "__main__":
    unittest.main()
