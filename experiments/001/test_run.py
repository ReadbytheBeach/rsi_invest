"""不需要网络或供应商数据的时间边界和模型一致性测试。"""

import json
import unittest

import numpy as np

import run


class PredictionTests(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(1)
        dates = np.arange("2023-09-01", "2024-03-01", dtype="datetime64[D]")
        self.days = dates[np.is_busday(dates)]
        self.close, self.open = rng.uniform(9, 11, (2, len(self.days), len(run.STOCKS)))
        self.us = rng.uniform(15, 16, len(self.days))

    def forecast(self):
        return run.forecast(self.days, self.close, self.open, self.days, self.us)

    def test_data_validation_and_adjustment(self):
        meta = dict(symbol="002371.SZ", currency="CNY", exchangeTimezoneName="Asia/Shanghai",
                    instrumentType="EQUITY", dataGranularity="1d")
        item = dict(meta=meta, timestamp=[1704159000, 1704245400], indicators={
            "quote": [dict(open=[10, 12], close=[12, 14], volume=[10, 0])],
            "adjclose": [dict(adjclose=[6, 7])]})

        def parse():
            return run.parse(json.dumps({"chart": {"result": [item]}}), "002371.SZ")

        _, close, opening = parse()
        np.testing.assert_allclose(close, [6, np.nan])
        np.testing.assert_allclose(opening, [5, np.nan])
        for key, bad in (("symbol", "600362.SS"), ("currency", "USD")):
            old, meta[key] = meta[key], bad
            with self.assertRaises(ValueError):
                parse()
            meta[key] = old
        item["timestamp"][1] = item["timestamp"][0]
        with self.assertRaises(ValueError):
            parse()

    def test_time_alignment_and_no_gap_fill(self):
        self.close[11, 0] = np.nan
        self.open[10, 1] = np.nan
        x, y, ok, us_day = run.examples(self.days, self.close, self.open, self.days, self.us)
        np.testing.assert_array_equal(us_day[1:], self.days[3:-3])
        np.testing.assert_allclose(x[1, -1], self.us[1:4] / self.us[:3] - 1)
        np.testing.assert_allclose(x[1, 0], self.close[2:5, 0] / self.close[1:4, 0] - 1)
        self.assertEqual(y[1, 0], self.open[6, 0] > self.open[5, 0])
        self.assertFalse(ok[8:12].any())
        self.assertFalse(ok[5:7, 1].any())
        self.assertTrue(ok[5:7, 0].all())

    def test_frozen_training_ignores_future(self):
        rows, _, frozen = self.forecast()
        cut = np.searchsorted(self.days, np.datetime64(run.SPLIT))
        self.open[cut:] = self.open[cut:][::-1]
        self.close[cut + 1:] *= 1.1
        self.us[cut:] *= 1.1
        changed, _, updated = self.forecast()
        self.assertEqual(frozen, updated)
        self.assertEqual(rows[0][0], str(self.days[cut]))
        for a, b in zip(rows[:len(run.STOCKS)], changed[:len(run.STOCKS)], strict=True):
            self.assertEqual(a[6:], b[6:])

    def test_daily_has_last_day_and_no_future_filter(self):
        self.open[-2:, :] = np.nan
        rows, _, frozen = self.forecast()
        signals = run.live_scores(self.days, self.close, frozen)
        for day, symbol, _, _, _, _, _, own, graph, graph_sox, _ in rows:
            self.assertAlmostEqual(graph, signals[day][symbol], places=10)
            if symbol not in run.EXTERNAL:
                self.assertEqual(graph, graph_sox)
            if not run.PARENTS[symbol]:
                self.assertEqual(own, graph)
        for day in self.days[-3:]:
            self.assertEqual(set(signals[str(day)]), set(run.STOCKS))
        self.close[-1, 0] = np.nan
        last = run.live_scores(self.days, self.close, frozen)[str(self.days[-1])]
        self.assertNotIn("002371.SZ", last)
        self.assertNotIn("688981.SS", last)
        self.assertIn("002230.SZ", last)


if __name__ == "__main__":
    unittest.main()
