"""离线回放的时序、持仓判断和成本检验。"""

import unittest
import cycles


class CycleTest(unittest.TestCase):
    def test_confirm_only_after_move(self):
        values = [100, 90, 107, 108, 130, 105, 104, 100, 119, 120]
        prices = dict(enumerate(values))
        expected = [(3, "up"), (6, "down"), (9, "up")]
        for end in range(1, len(values) + 1):
            self.assertEqual(
                list(cycles.turns(dict(enumerate(values[:end])))),
                [x for x in expected if x[0] < end],
            )
        self.assertEqual(
            list(cycles.filtered(prices, {i: {"s": 0.6} for i in prices}, 0.2).values()),
            [{}, {}, {}, {"s": 0.6}, {"s": 0.6}, {"s": 0.6}, {}, {}, {}, {"s": 0.6}],
        )

    def test_order_is_lagged_and_threshold_is_strict(self):
        a, b = "600362.SS", "601088.SS"
        ds = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]
        scores = dict(zip(ds, [{a: 0.52}, {a: 0.51, b: 0.55}, {a: 0.50}, {}]))
        quote = dict(open=10.0, close=10.0, prev_close=10.0, volume=10000, div=0, split=1)
        bars = {d: {a: quote, b: quote} for d in ds}
        for k, expected in {
            "base": ["", a, "", ""],
            "hold": ["", a, a, ""],
            "wait": ["", "", b, ""],
            "both": ["", "", b, ""],
        }.items():
            rows = cycles.replay(scores, bars, *cycles.policies[k])
            self.assertEqual([r["held"] for r in rows], expected)
            self.assertEqual(rows[-1]["equity"], round(100000 - sum(r["cost"] for r in rows), 2))
        bars[ds[1]] = {b: quote}  # 缺少 A 的开盘，B 仍有收盘价可拟单
        rows = cycles.replay(scores, bars, *cycles.policies["base"])
        self.assertEqual([r["held"] for r in rows], ["", "", b, ""])

    def test_distribution_changes_shares_not_profit(self):
        code = "601088.SS"
        dates = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]
        scores = {d: {code: 0.60} if d == dates[0] else {} for d in dates}
        bars = {}
        for i, d in enumerate(dates):
            price = 10.0 if i < 2 else 5.0
            bars[d] = {
                code: dict(
                    open=price,
                    close=price,
                    prev_close=price,
                    volume=10000,
                    div=0,
                    gift=0,
                    split=2 if i == 2 else 1,
                )
            }
        rows = cycles.replay(scores, bars, 0.5, False)
        self.assertEqual([r["trade"] for r in rows], ["", "buy", "", "sell"])
        self.assertEqual(rows[1]["equity"], rows[2]["equity"])
        self.assertEqual(rows[-1]["equity"], round(100000 - sum(r["cost"] for r in rows), 2))

    def test_fee_breaks(self):
        def cost(d, side="sell"):
            return cycles.fee(d, "601088.SS", side, 1000, 10, ".0005")

        self.assertEqual(cost("2012-05-31"), 20.50)
        self.assertEqual(cost("2012-06-01"), 20.38)
        self.assertEqual(cost("2012-09-03"), 20.30)
        self.assertEqual(cost("2015-08-03"), 20.20)
        self.assertEqual(cost("2022-04-29"), 20.10)
        self.assertEqual(cost("2023-08-28"), 15.10)
        self.assertEqual(cost("2023-08-28", "buy"), 10.10)

    def test_later_prices_cannot_change_scores(self):
        from datetime import date, timedelta
        import numpy as np

        rng = np.random.default_rng(217)
        bars = {}
        for i in range(1100):
            d = date(2009, 1, 1) + timedelta(days=i)
            if d.weekday() < 5:
                bars[d.isoformat()] = {
                    s: dict(open=10 + rng.normal(), change=rng.normal(), split=1.0, div=0.0)
                    for s in cycles.run.STOCKS
                }
        part = {d: b for d, b in bars.items() if d <= "2011-06-01"}
        before, _ = cycles.train(part, minimum=100)
        full, audit = cycles.train(bars, minimum=100)
        self.assertTrue(audit and before["2011-06-01"])
        self.assertTrue(all(last < str(y) for y, _, _, last, _, _ in audit))
        self.assertEqual(before, {d: p for d, p in full.items() if d in part})
