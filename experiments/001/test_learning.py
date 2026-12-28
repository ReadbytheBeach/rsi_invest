import json
import unittest

import learning


DAY = "2027-01-20"


def sale(rate, market="沪深", day=DAY, due=None):
    return dict(market=market, side="卖出", day=day, due=due,
                entry_day="2026-12-28", return_rate=rate)


class LearningTests(unittest.TestCase):
    def test_defaults_and_json(self):
        report = learning.review(DAY, [])
        self.assertEqual(set(report), {"沪深", "北交所", "港股通"})
        self.assertEqual(json.loads(json.dumps(report, allow_nan=False)), report)
        for market in report.values():
            self.assertEqual(market["n"], 0)
            self.assertIsNone(market["mean_return"])
            self.assertEqual(market["threshold"], .50)
            self.assertIn("0 笔", market["reason"])

    def test_window_counts_today_and_nineteen_days_back(self):
        trades = [sale(-.1, day=d) for d in (
            "2026-12-31", "2027-01-01", "2027-01-02", "2027-01-03", DAY, "2027-01-21")]
        result = learning.review(DAY, trades)["沪深"]
        self.assertEqual(result["n"], 4)
        self.assertEqual(result["threshold"], .50)
        self.assertAlmostEqual(result["mean_return"], -.1)

    def test_threshold_per_market_and_rolling_reset(self):
        trades = ([sale(-.01, day="2027-01-01")] + [sale(0) for _ in range(4)]
                  + [sale(.01, "北交所") for _ in range(5)])
        today = learning.review(DAY, trades)
        self.assertEqual(today["沪深"]["threshold"], .52)
        self.assertEqual(today["北交所"]["threshold"], .50)
        self.assertEqual(today["港股通"]["n"], 0)
        self.assertEqual(learning.review("2027-01-21", trades)["沪深"]["threshold"], .50)

    def test_zero_and_unrounded_positive(self):
        for rates in ([0, 0.0, -0., 0, 0], [.1, .2, -.3, 0, 0]):
            market = learning.review(DAY, [sale(r) for r in rates])["沪深"]
            self.assertEqual(market["mean_return"], 0)
            self.assertEqual(market["threshold"], .52)
            self.assertIn("5 笔", market["reason"])
        rates = [.1, .2, -.3, 0, 1e-9]
        self.assertEqual(learning.review(DAY, [sale(r) for r in rates])["沪深"]["threshold"], .50)

    def test_hk_confirmation_day(self):
        sale_hk = lambda d, due: sale(-.02, "港股通", d, due)
        trades = [sale_hk("2026-12-30", "2027-01-05"), sale_hk("2027-01-18", DAY),
                  sale_hk("2027-01-19", "2027-01-21"), sale_hk("2027-01-18", None),
                  sale_hk("2027-01-21", DAY), sale_hk("2027-01-19", "2027-01-18")]
        self.assertEqual(learning.review(DAY, trades)["港股通"]["n"], 2)

    def test_skip_buys_missing_matches_and_invalid_rates(self):
        trades = [dict(sale(-1), side="买入"), sale(-.5, "对照"),
                  dict(sale(.2), entry_day=None), dict(sale(.2), entry_day="2027-02-10")]
        trades.extend(sale(x) for x in (None, False, float("nan"), float("inf"), "0.03"))
        self.assertEqual(learning.review(DAY, trades)["沪深"]["n"], 0)


if __name__ == "__main__":
    unittest.main()
