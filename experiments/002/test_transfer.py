"""使用合成样本测试迁移与评分，不运行行情下载。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import numpy as np

import transfer as tr
import universe
import crosscheck


class TransferTests(unittest.TestCase):
    def test_membership_uses_only_eligible_codes(self):
        codes = list(tr.run.STOCKS[:7]) + [f"{i:06d}.SZ" for i in range(50000, 50293)]
        groups = universe.split(codes)
        self.assertEqual(groups, universe.split(codes[::-1]))
        self.assertEqual([len(group) for group in groups.values()], [100, 100, 93])
        self.assertEqual(set(sum(groups.values(), [])), set(codes) - set(tr.run.STOCKS))
        with self.assertRaises(ValueError):
            universe.split(codes[:-1] + codes[:1])
        with self.assertRaises(ValueError):
            tr.validate_groups(groups)

    def test_frozen_predictions_and_time_order(self):
        pairs = tr.load_models()
        self.assertEqual(len(pairs), 7)
        prices = np.asarray([10.0, 11.0, 10.0, 13.0, 14.0, 13.0, 10.0, 11.0, 10.0, 9.0])
        upstream = {s: tr.run.changes(prices + i) for i, s in enumerate(tr.run.STOCKS)}
        with patch.object(tr.run, "fit", side_effect=AssertionError):
            result = tr.observations(pairs, prices, prices, upstream)
        # T=3 的标签比较第 4、5 个下标对应的开盘，严格上涨才算 1。
        np.testing.assert_equal(result[:, 2], [0.0, 0.0, 1.0, 0.0, 0.0])
        future = prices.copy()
        future[4:] = future[4:][::-1]
        changed = {s: tr.run.changes(future + i) for i, s in enumerate(tr.run.STOCKS)}
        actual = tr.observations(pairs, future, future, changed)
        np.testing.assert_array_equal(actual[0, :2], result[0, :2])
        missing = prices.copy()
        missing[4] = np.nan
        self.assertTrue(np.isnan(tr.observations(pairs, prices, missing, upstream)[0, 2]))
        upstream["600362.SS"][0] = np.nan
        self.assertTrue(np.isnan(tr.observations(pairs, prices, prices, upstream)[0, 1]))

    def test_missing_sessions_are_not_compressed(self):
        calendar = np.arange(6)
        values = tr.align(calendar, (np.array([0, 1, 3, 4, 5]), np.ones(5), np.ones(5)))
        self.assertTrue(np.isnan(values[:, 2]).all())
        self.assertTrue(np.isnan(tr.run.changes(values[0])).any(axis=1).all())

    def test_out_of_range_open_cannot_be_a_label(self):
        raw = {
            "chart": {
                "result": [
                    {
                        "meta": dict(
                            symbol="600000.SS",
                            currency="CNY",
                            instrumentType="EQUITY",
                            exchangeTimezoneName="Asia/Shanghai",
                            dataGranularity="1d",
                        ),
                        "timestamp": [1704159000, 1704245400],
                        "indicators": {
                            "quote": [
                                dict(
                                    close=[4, 5],
                                    open=[8, 5],
                                    volume=[100, 0],
                                    high=[5, 5],
                                    low=[3, 4],
                                )
                            ],
                            "adjclose": [dict(adjclose=[4, 5])],
                        },
                    }
                ]
            }
        }
        _, close, op = tr.series(json.dumps(raw).encode(), "600000.SS")
        self.assertEqual(close[0], 4.0)
        self.assertTrue(np.isnan(close[1]) and np.isnan(op).all())

    def test_date_equal_weight_and_missing_pairs(self):
        obs = np.zeros((2, 40, 3))
        obs[:, ::2, 0] = 1
        obs[:, 1::2, 1] = 1
        obs[1, ::2, 2] = np.nan
        result = tr.metrics(obs)
        self.assertEqual(result["pairs"], 60)
        self.assertEqual(result["own"], 0.5)
        self.assertEqual(result["graph"], 0.5)
        self.assertEqual((result["lo"], result["delta"], result["hi"]), (0.0, 0.0, 0.0))
        self.assertFalse(tr.passes(result))

    def test_gate_and_uncertainty(self):
        row = dict(hi=-0.00001, graph=0.249, stocks=80, days=80, potential_days=100)
        self.assertTrue(tr.passes(row))
        for k, v in (("days", 79), ("stocks", 79), ("hi", 0.0), ("graph", 0.25)):
            self.assertFalse(tr.passes(dict(row, **{k: v})))
        x = np.arange(40.0)
        np.testing.assert_array_equal(tr.interval(x), tr.interval(x))

    def test_comparison_is_only_used_after_prediction(self):
        values = np.ones((3, 3))
        labels = tr.mask_labels(values, np.arange(8), {"4", "5", "7"})
        np.testing.assert_equal(values, np.ones((3, 3)))
        np.testing.assert_equal(labels[:, :2], values[:, :2])
        np.testing.assert_equal(labels[:, 2], [1, np.nan, np.nan])

    def test_supplement_never_replaces_a_file_or_a_disputed_day(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "qq").mkdir()
            (root / "sina").mkdir()
            rows = [
                dict(day=day, open=price, volume=100)
                for day, price in [("2025-12-31", 1), ("2026-12-25", 4), ("2026-12-28", 5)]
            ]
            path = root / "sina" / "sh600000-2026.json"
            path.write_text(json.dumps(rows))
            args = (root, "600000.SS", *crosscheck.PERIODS[-1], False)
            self.assertEqual(crosscheck.alternate(*args, False), {})
            self.assertEqual(crosscheck.alternate(*args, True), {"2026-12-25": 400})
            self.assertEqual(
                crosscheck.audit_file(root, args[1], "2024-01-01", True).parent.name, "qq"
            )
            qq = {"data": {"sh600000": {"day": [["2026-12-25", 3, 3, 3, 3, 100]]}}}
            (root / "qq" / path.name).write_text(json.dumps(qq))
            with patch.object(crosscheck, "yahoo", return_value={"2026-12-25": 400}):
                self.assertEqual(crosscheck.matched_days(root, args[1], True), set())
            with self.assertRaises(ValueError):
                crosscheck.sina(json.dumps(rows[::-1]))
            with self.assertRaises(ValueError):
                tr.evaluate(root, root, supplement=True)

    def test_published_counts_retain_missing_and_disputed_separately(self):
        stats = crosscheck.summary({"stock1": ({"d": 3, "e": 2}, {"d": 4})}, {"d", "e"})
        original = dict(sample={"A": ["stock1"]}, reference="tencent", note="test")
        for start, _ in crosscheck.PERIODS:
            original[start[:4]] = {"A": stats}
        public = crosscheck.aggregate(original)
        self.assertNotIn("stock1", json.dumps(public))
        self.assertEqual(public["2026"]["A"]["affected_stocks"], 1)
        self.assertEqual(public["2026"]["A"]["reference_missing"], 1)
        self.assertEqual(stats["by_stock"], {"stock1": 1})

    def test_cross_source_counts(self):
        self.assertIsNone(crosscheck.cents(12, 0))
        self.assertEqual(crosscheck.cents(1.15, 80, 2), 230)
        stats = crosscheck.summary({"a": ({"d": 3, "e": 2}, {"d": 4})}, {"d", "e", "f"})
        self.assertEqual(
            [stats[k] for k in ("paired", "differences", "qq_missing", "both_missing")],
            [1, 1, 1, 1],
        )


if __name__ == "__main__":
    unittest.main()
