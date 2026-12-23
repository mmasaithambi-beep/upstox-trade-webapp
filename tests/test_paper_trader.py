import tempfile, time, unittest
from unittest import mock
from paper_trader import config as C, feeds, signals
from paper_trader.broker import Account

ETF, LINK = C.ASSETS["NIFTY 50"], C.ASSETS["LINK"]
PARTS = {"trend": dict(pts=25, of=25, available=True, why=["x"])}
T0 = 1_798_000_000


def bar(t, o, h, l, c):
    return dict(t=t, o=o, h=h, l=l, c=c, v=1, oi=0)


class Broker(unittest.TestCase):
    def setUp(self):
        self.a = Account(tempfile.mkdtemp())
        self.a.mark(T0)

    def buy(self, asset=ETF, stop=0.02, now=T0):
        return self.a.enter("X", asset, 100.0, stop, 80, PARTS, now=now)

    def test_loss_at_stop_within_risk_budget(self):
        self.assertIsNone(self.buy(LINK, 0.03))
        p = self.a.s["position"]
        tr = self.a.manage(LINK, [bar(T0 + 60, 100, 100, p["stop"] - 1, 97)], now=T0 + 120)
        self.assertEqual(tr["reason"], "stop loss")
        self.assertLessEqual(-tr["pnl"], C.STARTING_CAPITAL * C.RISK_PER_TRADE * 1.001)
        self.assertAlmostEqual(self.a.equity(), C.STARTING_CAPITAL + tr["pnl"], 6)

    def test_gap_fills_at_open_not_stop(self):
        self.buy()
        tr = self.a.manage(ETF, [bar(T0 + 60, 90, 91, 89, 90)], now=T0 + 120)
        self.assertAlmostEqual(tr["exit"], 90 * (1 - ETF["cost"]["slip"]))

    def test_stop_wins_when_bar_hits_both(self):
        self.buy()
        self.assertEqual(self.a.manage(ETF, [bar(T0 + 60, 100, 120, 80, 100)], now=T0 + 120)["result"], "LOSS")

    def test_bars_before_entry_ignored(self):
        self.buy()
        self.assertIsNone(self.a.manage(ETF, [bar(T0 - 60, 100, 120, 80, 100)], now=T0 + 60))

    def test_forming_bar_is_rechecked(self):
        self.buy()
        self.a.manage(ETF, [bar(T0 + 60, 100, 100, 99.9, 100)], now=T0 + 70)
        self.assertIsNotNone(self.a.manage(ETF, [bar(T0 + 60, 100, 100, 90, 92)], now=T0 + 200))

    def test_target_win_and_breakeven(self):
        self.buy()
        self.assertEqual(self.a.manage(ETF, [bar(T0 + 60, 100, 106, 100, 106)], now=T0 + 120)["result"], "WIN")
        self.buy(now=T0 + 200)
        tr = self.a.manage(ETF, [bar(T0 + 240, 100, 102.5, 100, 102), bar(T0 + 300, 102, 102, 99, 99)], now=T0 + 400)
        self.assertEqual(tr["reason"], "breakeven stop")
        self.assertGreater(tr["pnl"], -5)

    def test_one_position_and_stop_cap(self):
        self.assertIn("exceed 5%", self.buy(stop=0.05))
        self.assertIsNone(self.buy())
        self.assertIn("already open", self.buy())

    def test_exposure_never_grows_after_loss(self):
        self.buy(stop=0.04)
        last = self.a.s["position"]["notional"]
        self.a.manage(ETF, [bar(T0 + 60, 100, 100, 90, 95)], now=T0 + 120)
        self.buy(stop=0.02, now=T0 + 200)
        self.assertLessEqual(self.a.s["position"]["notional"], last)

    def test_breakers(self):
        self.a.s["cash"] = 97_900
        self.assertIn("daily loss limit reached", self.a.breakers(T0))
        self.a.s["cash"] = 89_000
        self.assertIn("max drawdown reached: halted", self.a.breakers(T0))
        self.a.s["cash"] = 100_000
        self.a.s["trades"] = [dict(pnl=-1, exit_t=T0, notional=1e4)] * 3
        self.assertTrue(self.a.breakers(T0))
        self.a.roll(T0 + 86400)
        self.assertFalse(self.a.breakers(T0 + 86400))

    def test_persists(self):
        self.buy()
        self.a.save()
        self.assertEqual(Account(self.a.dir).s["position"], self.a.s["position"])


class Signals(unittest.TestCase):
    def frames(self, up=True):
        def mk(n, step):
            px, out, end = 100.0, [], time.time() // 900 * 900
            for i in range(n):
                c = px * (1 + (0.002 if up else -0.002) * (1 if i % 3 else -0.8))
                out.append(dict(t=int(end - (n - i) * step), o=px, h=max(px, c) * 1.0005, l=min(px, c) * .9995, c=c, v=100, oi=0))
                px = c
            return out
        now = time.time()
        return dict(d=mk(200, 86400), h1=mk(200, 3600), m15=mk(200, 900), m1=[bar(now - 30, 1, 1, 1, 1)],
                    open=True, close=None, vol=None, vol_kind="daily", turnover=1e9, chain=None)

    def test_missing_data_scores_zero(self):
        _, p = signals.score(self.frames())
        for k in ("volume", "options", "order_book"):
            self.assertEqual((p[k]["pts"], p[k]["available"]), (0, False))

    def test_downtrend_closed_and_stale_are_vetoed(self):
        f = self.frames(False)
        v, p = signals.score(f)
        _, g = signals.gates(LINK, f, v, p, None)
        self.assertIn("daily downtrend (long-only)", g)
        f["m1"][0]["t"] -= 3600
        self.assertTrue(any("min old" in x for x in signals.gates(LINK, f, v, p, None)[1]))
        f["open"] = False
        self.assertIn("market closed", signals.gates(LINK, f, v, p, None)[1])

    def test_score_of_exactly_70_is_rejected(self):
        f = self.frames()
        v, _ = signals.score(f)
        full = lambda n: {str(i): dict(pts=x, of=x, available=True, why=[]) for i, x in enumerate(n)}
        self.assertTrue(any(x.startswith("score") for x in signals.gates(LINK, f, v, full([25, 25, 20]), None)[1]))
        self.assertFalse(any(x.startswith("score") for x in signals.gates(LINK, f, v, full([25, 25, 21]), None)[1]))

    def test_indicators(self):
        self.assertEqual(signals.rsi([float(i) for i in range(30)]), 100)
        self.assertEqual(signals.rsi([5.0] * 30), 50)
        b = [bar(i, 10, 11, 9, 10) for i in range(40)]
        self.assertAlmostEqual(signals.atr(b), 2)

    def test_max_pain_and_iv(self):
        rows = [dict(k=k, type=t, oi=oi, ltp=p, doi=1, vol=1) for k, t, oi, p in
                [(90, "CE", 1, 10.5), (100, "CE", 50, 2.0), (110, "CE", 100, .1),
                 (90, "PE", 100, .1), (100, "PE", 50, 2.0), (110, "PE", 1, 10.5)]]
        asof = str(feeds.day(T0))
        v = signals.options_view(dict(rows=rows, expiry=T0 + 7 * 86400, asof=asof), 100, now=T0)
        self.assertEqual(v["max_pain"], 100)
        self.assertAlmostEqual(v["atm_iv"], 2 / (0.3989 * 100 * (7 / 365) ** .5), 2)

    def test_forming_bar_dropped(self):
        self.assertEqual(len(feeds.completed([bar(0, 1, 1, 1, 1), bar(900, 1, 1, 1, 1)], 900, now=1000)), 1)


class Config(unittest.TestCase):
    def test_valid_and_rejects_conflicts(self):
        C.validate()
        for k, v in dict(MODE="live", MAX_STOP_PCT=.06, MAX_ALLOCATION=2, MIN_SCORE=60, MAX_POSITIONS=2).items():
            with mock.patch.object(C, k, v), self.assertRaises(ValueError):
                C.validate()


if __name__ == "__main__":
    unittest.main()
