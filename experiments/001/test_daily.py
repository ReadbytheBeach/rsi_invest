import unittest
from datetime import date, timedelta
from unittest.mock import patch
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

import bj
import daily
import hk
import ledger


class Trial(unittest.TestCase):
    def test_total(self):
        full = daily.account(daily.ZERO, ledger.initial(50000), ledger.initial(15000),
                             dict(cash=hk.START_HKD, count=0, fees=0), [])
        self.assertEqual((full["equity"], full["total_return"]), (100000, 0))
        self.assertEqual(round(hk.START_HKD * daily.FX, 2), 35000)

    def test_trial_no_weekend_order_and_last_sell(self):
        code = "002475.SZ"
        bars = {code: dict(open=45, close=46, prev_close=44, volume=800)}
        signals = {code: 0.6}
        first = daily.advance(ledger.initial(50000), bars, "2026-12-25", signals)
        self.assertFalse(first["trades"])
        self.assertEqual(daily.advance(first, bars, "2026-12-25", signals), first)
        second = daily.advance(first, bars, "2026-12-28", signals)
        self.assertEqual(second["position"]["qty"], 200)
        self.assertEqual(second["trades"][0]["signal_day"], "2026-12-25")
        self.assertLessEqual(50000 - second["cash"], 10000)
        last = daily.advance(second, bars, "2027-02-25", signals)
        self.assertIsNone(last["pending"])
        closed = daily.advance(last, bars, daily.EXIT, signals)
        self.assertIsNone(closed["position"])
        self.assertEqual(closed["trades"][0]["side"], "sell")
        blocked = daily.advance(last, {}, daily.EXIT, signals)
        self.assertTrue(blocked["position"])
        self.assertFalse(blocked["trades"])

    def test_mature_forecasts_only(self):
        bars = {d: {"s": {"adj_open": 1+i}} for i,d in enumerate(["2026-12-25","2026-12-28","2026-12-29"])}
        r = dict(main=dict(day="2026-12-25"), signals={"s":.7}, own_signals={"s":.5})
        self.assertEqual(daily.score([r], bars, "2026-12-28")["n"], 0)
        value = daily.score([r,r,r], bars, "2026-12-29")
        self.assertEqual(value["n"], 1)
        self.assertAlmostEqual(value["brier"], .09)

    def test_period(self):
        self.assertEqual(daily.ready(date(2027,2,13)), "2027-02-04")
        self.assertEqual(daily.ready(date(2027,2,28)), daily.EXIT)
        with self.assertRaises(ValueError):
            daily.collect("2027-03-01", Path("."), [])

    def test_weekly_snapshot(self):
        seed = Path(__file__).resolve().parents[2] / "paper/2026-12-27.json"
        if not seed.exists():
            self.skipTest("Initial report unavailable")
        row = json.loads(seed.read_text())
        with TemporaryDirectory() as d:
            output = Path(d)
            daily.render(row, [], output)
            ET.parse(output / "reports/2026-12-27.svg")
            self.assertTrue((output / "reports/weekly/2026-W52.md").exists())
            with self.assertRaises(ValueError):
                daily.collect(daily.ZERO, output, [row])

    def test_no_broker_actions(self):
        state = ledger.initial(15000)
        with patch.object(bj, "update", side_effect=ValueError):
            result = daily.submarket(bj, "2026-12-28", Path("."), state, "北交所")
        self.assertEqual(result["state"], state)
