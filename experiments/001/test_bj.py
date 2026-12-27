import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import bj
import ledger


def synthetic(end):
    first = date(2026, 6, 1)
    result = {}
    while first <= date.fromisoformat(end):
        if bj._session(first):
            op = round(10 + len(result) * 0.01, 2)
            result[str(first)] = dict(open=op, close=op + 0.01, volume=12000)
        first += timedelta(days=1)
    return result


class BJTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)

    def update(self, day, previous=None):
        with patch.object(bj, "_load", side_effect=lambda *args: synthetic(args[-1])):
            return bj.update(day, self.cache, previous)

    def test_calendar_and_start(self):
        self.assertEqual(bj._asof(date(2027, 2, 12)), "2027-02-04")
        self.assertEqual(bj._asof(date(2027, 1, 3)), "2026-12-31")
        state = self.update("2026-12-27")["state"]
        self.assertEqual(state["capital"], 15000.0)
        self.assertEqual(state["cash"], 15000.0)
        self.assertEqual(state["equity"], 15000.0)
        self.assertEqual(state["total_return"], 0)
        self.assertIsNotNone(state["pending"])
        self.assertEqual(state["trade_count"], 0)
        self.assertEqual(state["day"], "2026-12-25")
        account = self.update("2026-12-28", state)["state"]
        self.assertEqual(account["trade_count"], 1)
        self.assertLessEqual(15000 - account["cash"], 3000)
        self.assertAlmostEqual(account["total_return"], account["equity"] / 15000 - 1)
        with self.assertRaises(ValueError):
            self.update("2026-12-28", ledger.initial())
        self.assertGreaterEqual(account["position"]["qty"], 100)
        self.assertEqual(account, self.update("2026-12-28", account)["state"])
        self.assertEqual(account, json.loads(json.dumps(account, allow_nan=False)))
        self.assertFalse(set(bj.LIMITS) & set(ledger.LIMITS))

    def test_halt_and_gaps(self):
        state = self.update("2026-12-27")["state"]
        with patch.object(bj, "_load", side_effect=ValueError("缺日线")):
            frozen = bj.update("2026-12-28", self.cache, state)
        self.assertIn("暂停", frozen["markdown"])
        self.assertEqual(state, frozen["state"])
        self.assertEqual(self.update("2026-12-29", state)["state"]["trade_count"], 0)
        bars = {k: dict(open=13, prev_close=10, close=12, volume=1000) for k in bj.NAMES}
        skipped = ledger.step(state, "2026-12-28", bars, {}, limits=bj.LIMITS)
        self.assertEqual(skipped["trade_count"], 0)

    def test_parse(self):
        day = "2026-12-25"
        row = dict(day=day, open=10, close=11, low=9, high=12, volume=1500)
        def parse(rows):
            return bj._parse(json.dumps(rows), "920593.BJ", day, True)
        self.assertEqual(len(parse([row, dict(row, day="2026-12-28")])), 1)
        self.assertIsNone(bj._probability(parse([row])))
        for rows in ([row, row], [dict(row, volume=0)], [dict(row, high=2)]):
            with self.assertRaises(ValueError):
                parse(rows)
        with self.assertRaises(ValueError):
            bj._parse(json.dumps(dict(rc=0, data=dict(code="920185"))), "920593.BJ", day)

    def test_last_signal_sell_only_and_freeze(self):
        state = self.update("2027-02-24")["state"]
        before = self.update("2027-02-25", state)["state"]
        self.assertEqual([t["side"] for t in before["trades"]], ["buy"])
        self.assertIsNone(before["pending"])
        # 即使恢复了错误的买入计划，也不得续持或重新买入。
        before["pending"] = state["pending"]
        result = self.update("2027-02-26", before)
        last = result["state"]
        self.assertEqual([t["side"] for t in last["trades"]], ["sell"])
        self.assertIsNone(last["position"])
        self.assertIsNone(last["pending"])
        for day in ("2027-02-27", "2027-02-28", "2027-03-01"):
            self.assertEqual(self.update(day, last)["state"], last)
        late = self.update("2027-02-27", before)
        self.assertEqual(late["state"]["trade_count"], 1)
        self.assertIn("未卖出", late["markdown"])
        self.assertIsNone(late["state"]["pending"])

    def test_final_halt_or_limit(self):
        before = self.update("2027-02-25", self.update("2027-02-24")["state"])["state"]
        def at_limit(*args):
            rows = synthetic("2027-02-26")
            rows["2027-02-26"]["open"] = round(rows["2027-02-25"]["close"] * .7, 2)
            return rows
        for effect in (ValueError("停牌"), at_limit):
            with patch.object(bj, "_load", side_effect=effect):
                result = bj.update("2027-02-26", self.cache, before)
            self.assertIsNotNone(result["state"]["position"])
            self.assertIsNone(result["state"]["pending"])
            self.assertEqual(result["state"]["trades"], [])
            self.assertNotIn("顺延", result["markdown"])
            self.assertIn("未卖出", result["markdown"])
            final = self.update("2027-02-28", result["state"])
            self.assertEqual(final["state"], result["state"])
            self.assertIn("未卖出", final["markdown"])


if __name__ == "__main__":
    unittest.main()
