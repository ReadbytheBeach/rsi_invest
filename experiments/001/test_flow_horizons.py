"""Synthetic multi-scale checks, independent of market data and the execution engine."""
from datetime import date, timedelta
from pathlib import Path
import runpy
import unittest

SKILL = Path(__file__).resolve().parents[2] / "skills/analyze-flow-horizons"
analyze = runpy.run_path(str(SKILL / "scripts/flow_horizons.py"))["analyze"]


def series(values, kind="amount", **changes):
    days = [str(date(2020, 1, 1) + timedelta(days=i)) for i in range(len(values))]
    args = dict(as_of=days[-1], sessions=days, values=values, kind=kind)
    return analyze(**dict(args, **changes))["windows"]


class FlowHorizons(unittest.TestCase):
    def test_all_windows_and_nonoverlapping_segments(self):
        rows = series([-1] * 500 + [1] * 500)
        inner = 0
        for n in (1, 5, 20, 60, 120, 250, 500):
            w = rows[str(n)]
            self.assertEqual(w["current"]["net"], n)
            self.assertLess(w["previous"]["end"], w["current"]["start"])
            if inner:
                self.assertEqual(w["outer"]["net"], n-inner)
                self.assertLess(w["outer"]["end"], rows[str(inner)]["current"]["start"])
            inner = n
        self.assertEqual(rows["500"]["previous"]["net"], -500)

    def test_frequency_amount_and_turnover_are_distinct(self):
        week = series([-2, -1, 12, -4, -1], turnover=[100, 110, 120, 130, 140])["5"]["current"]
        self.assertEqual((week["in_days"], week["out_days"], week["net"]), (1, 4, 4))
        self.assertAlmostEqual(week["net_share"], 4/600)
        self.assertEqual(week["without_peak"], [-8, -8])
        self.assertEqual(series([4, -4, 0, 0, 0])["5"]["current"]["without_peak"], [-4, 4])
        with_gap = series([2, 3, 4, 1, 0], turnover=[4, 4, None, 3, 2])["5"]["current"]
        self.assertNotIn("net_share", with_gap)

    def test_direction_does_not_become_amount(self):
        w = series([-1, 0, 1, -1, 1], "direction")["5"]["current"]
        self.assertEqual((w["in_days"], w["out_days"], w["zero_days"]), (2, 2, 1))
        self.assertFalse(w.keys() & {"net", "net_share", "without_peak"})

    def test_gap_cannot_be_filled_from_earlier_or_future_days(self):
        w = series([500, 1, None, 0, 1, 1, 900], as_of="2020-01-06")
        self.assertEqual(w["1"]["current"]["net"], 1)
        self.assertEqual(w["5"]["current"]["observed"], 4)
        self.assertNotIn("net", w["5"]["current"])
        self.assertNotIn("in_days", w["20"]["current"])

    def test_reject_invalid_inputs(self):
        for kwargs in (dict(values=[True]), dict(values=[float("nan")]),
                       dict(values=[2], kind="direction"), dict(values=[1], turnover=[]),
                       dict(values=[1, 2], sessions=["2020-01-02"] * 2)):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                series(**kwargs)
