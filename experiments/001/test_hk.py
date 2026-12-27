from datetime import date, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import hk


class HongKongTests(unittest.TestCase):
    def test_calendar(self):
        eve = hk.session(date(2026, 12, 27))
        self.assertEqual(str(eve), "2026-12-24")
        self.assertEqual(str(hk.session(eve, 1)), "2026-12-28")
        self.assertEqual(str(hk.session(date(2026, 12, 31), 1)), "2027-01-04")
        self.assertEqual(str(hk.session(date(2027, 2, 5), 1)), "2027-02-10")

    def test_lot_costs_and_no_backfill(self):
        end = date(2026, 12, 28)
        code = "1810.HK"
        bars = {code: {end: (25, 26)}}
        sim = hk.simulate(None, end, bars, {})
        self.assertEqual(sim["cash"], 40943.81)
        self.assertEqual(round(sim["cash"] * hk.CNY_PER_HKD, 2), 35000.00)
        self.assertIsNone(sim["trade"])
        sim.update(day="2026-12-24", next=str(end), target=code)
        state = hk.simulate(sim, end, bars, {code: {}})
        self.assertEqual(state["trade"]["qty"], 200)
        self.assertEqual(state["fees"], 21.2)
        self.assertEqual(state["cash"], 41122.61)
        self.assertIsNone(hk.simulate(sim, end, bars, {code: {str(end): "estimate"}})["trade"])
        self.assertIsNone(hk.simulate(sim, end, {code: {}}, {})["trade"])
        self.assertIsNone(hk.simulate(sim, date(2026, 12, 29), bars, {})["trade"])
        state.update(day=str(end))
        self.assertEqual(hk.simulate(state, end, bars, {}), state)

    def test_single_lot_requires_cash_including_costs(self):
        code = "0700.HK"
        bars = {code: {hk.FIRST: (409, 410)}}
        prev = dict(day="2026-12-24", next=str(hk.FIRST), target=code,
                    cash=hk.START_HKD, fees=0.0, count=0, trade=None)
        blocked = hk.simulate(prev, hk.FIRST, bars, {code: {}})
        self.assertIsNone(blocked["trade"])
        self.assertEqual(blocked["cash"], hk.START_HKD)
        bars[code][hk.FIRST] = (408, 410)
        self.assertEqual(hk.simulate(prev, hk.FIRST, bars, {code: {}})["trade"]["qty"], 100)

    def test_initial_plan_repeat_and_week_change(self):
        bars = {date(2026, 12, d): (100, px) for d, px in ((18, 100), (23, 110), (24, 121))}
        scores = {"0700.HK": 0.48, "1810.HK": 0.51}
        with TemporaryDirectory() as td, patch.object(hk, "history", return_value=(bars, {})), \
                patch.object(hk, "forecast", return_value=(scores, 500)):
            one = hk.update("2026-12-27", Path(td), None)
            self.assertIn("+21.00%", one["markdown"])
            self.assertIn("+10.00%", one["markdown"])
            self.assertEqual(one["state"]["target"], "1810.HK")
            self.assertEqual(one, hk.update("2026-12-27", Path(td), one["state"]))
            json.dumps(one, allow_nan=False)

    def test_last_session_executes_only_existing_plan(self):
        prev = dict(day="2027-02-25", next="2027-02-26", target="1810.HK",
                    cash=hk.START_HKD, fees=0.0, count=0, trade=None)
        with TemporaryDirectory() as td, patch.object(hk, "datetime") as clock, \
                patch.object(hk, "history", return_value=({hk.LAST: (25, 26)}, {})), \
                patch.object(hk, "forecast") as model:
            clock.now.return_value = datetime(2027, 3, 1, 19)
            last = hk.update("2027-02-26", Path(td), prev)["state"]
            self.assertEqual(last["count"], 1)
            self.assertEqual(last["trade"]["net"], 178.8)
            self.assertIsNone(last["next"])
            self.assertIsNone(last["target"])
            for day in ("2027-02-27", "2027-02-28", "2027-03-01"):
                closed = hk.update(day, Path(td), last)["state"]
                self.assertEqual(closed["cash"], last["cash"])
                self.assertEqual(closed["count"], 1)
                self.assertIsNone(closed["trade"])
                self.assertIsNone(closed["next"])
                self.assertIsNone(closed["target"])
            self.assertEqual(hk.update("2027-02-27", Path(td), prev)["state"]["count"], 0)
            model.assert_not_called()

    def test_holiday_before_first_session_of_week(self):
        bars = {date(2027, 2, d): (10, d * 10) for d in (4, 5)}
        scores = {"0700.HK": 0.48, "1810.HK": 0.51}
        with TemporaryDirectory() as td, patch.object(hk, "datetime") as clock, \
                patch.object(hk, "history", return_value=(bars, {})), \
                patch.object(hk, "forecast", return_value=(scores, 500)):
            clock.now.return_value = datetime(2027, 2, 9, 19)
            result = hk.update("2027-02-09", Path(td), None)
            self.assertIn("| +25.00% |  | 48.00% |", result["markdown"])
            self.assertEqual(result["state"]["next"], "2027-02-10")


if __name__ == "__main__":
    unittest.main()
