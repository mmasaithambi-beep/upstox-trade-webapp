import copy, json, random, unittest
from paper_trader import shares as P


def rows(day, rng, px, mult=None, skip=()):
    out = []
    for n, k in enumerate(px):
        o = px[k]
        px[k] = c = o * (1 + rng.gauss(0.0002 * (n - 5), 0.015))
        q = (mult or {}).get(k, 1)
        if k not in skip:
            out.append((k, "INE" + k, o * q, max(o, c) * q * 1.001, min(o, c) * q * 0.999, c * q, 1e8 + n))
    return out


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
            m, s, log = P.Market(lambda *a: False), P.fresh() | dict(next_in=99), []
            s["positions"]["A"] = dict(symbol="A", qty=10, cost=100.0, fee=0.0, price=100.0, factor=1.0, bought="D0", missing=0)
            for d, c in enumerate((100, fall, 70)):
                m.add(f"D{d}", [("A", "INEA", c * 1.01, c * 1.02, c * 0.99, c, 3e8)])
                P.step(s, m, log, P.STOP)
            return [(x["event"], x["day"]) for x in log]
        self.assertEqual(go(79), [("STOP HIT", "D1"), ("SELL", "D2")])
        self.assertEqual(go(81), [("STOP HIT", "D2")])

    def test_charges(self):
        self.assertAlmostEqual(P.charges(10_000, "BUY"), 20 + .307 + .18 * 20.307 + 10 + 1.5, places=2)
        self.assertGreater(P.charges(10_000, "SELL"), 50)


if __name__ == "__main__":
    unittest.main()
