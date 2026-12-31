import json
import tempfile
import unittest
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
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
            result[str(first)] = dict(open=op, close=round(op + 0.01, 2), volume=12000)
        first += timedelta(days=1)
    return result


def auction(day):
    bars = synthetic(day)
    if day not in bars:
        return {}
    prev = list(bars.values())[-2]["close"]

    def band(rate):
        return float((Decimal(str(prev)) * Decimal(rate)).quantize(Decimal(".01"), ROUND_HALF_UP))
    return {s: dict(day=day, prev_close=prev, open=bars[day]["open"], volume=100000,
                    upper=band("1.3"), lower=band("0.7")) for s in bj.NAMES}


class BJTest(unittest.TestCase):
    def setUp(self):
        # 保留恢复后的日历、休市和退出情景，实际暂停期另测。
        self.enterContext(patch.object(bj, "RESUME_ON", date(2027, 1, 4)))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)

    def update(self, day, previous=None, evidence=True):
        with patch.object(bj, "_load", side_effect=lambda *args: synthetic(args[-1])):
            return bj.update(day, self.cache, previous,
                             auction=auction(day) if evidence is True else evidence)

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
        self.assertEqual(account["trades"][0]["source"], "auction")
        self.assertEqual(account["trades"][0]["qty"], state["order"]["qty"])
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
        self.assertEqual(state["equity"], frozen["state"]["equity"])
        self.assertIsNone(frozen["state"]["pending"])
        self.assertIsNone(frozen["state"]["order"])
        self.assertTrue(frozen["state"]["unverified"])
        self.assertEqual(self.update("2026-12-29", state)["state"]["trade_count"], 0)
        bars = {k: dict(open=13, prev_close=10, close=12, volume=1000) for k in bj.NAMES}
        skipped = ledger.step(state, "2026-12-28", bars, {}, limits=bj.LIMITS)
        self.assertEqual(skipped["trade_count"], 0)

    def test_auction_guard_and_recovery(self):
        before = self.update("2026-12-27")["state"]
        code = before["pending"]["code"]
        day = "2026-12-28"
        for field, value in (("day", "2026-12-25"), ("prev_close", 9), ("upper", 12),
                             ("volume", 0), ("open", 5)):
            evidence = auction(day)
            evidence[code][field] = value
            result = self.update(day, before, evidence)["state"]
            self.assertIsNone(result["position"])
            self.assertTrue(result["unverified"])
        frozen = self.update(day, before, None)["state"]
        self.assertEqual(frozen["trade_count"], 0)
        self.assertTrue(frozen["unverified"])
        resumed = self.update("2026-12-29", frozen, None)["state"]
        self.assertFalse(resumed.get("unverified"))
        self.assertIsNotNone(resumed["pending"])
        held = self.update(day, before)["state"]
        with_rights = auction("2026-12-29")
        with_rights[code]["prev_close"] -= 1
        frozen = self.update("2026-12-29", held, with_rights)["state"]
        self.assertTrue(frozen["unverified"])
        self.assertTrue(frozen["action_hold"])
        self.assertTrue(self.update("2026-12-30", frozen)["state"]["unverified"])
        self.assertEqual(frozen["position"], held["position"])
        self.assertEqual(frozen["equity"], held["equity"])

    def test_weekend_does_not_backfill_friday(self):
        before = self.update("2027-01-07")["state"]
        saturday = self.update("2027-01-09", before, auction("2027-01-08"))["state"]
        self.assertTrue(saturday["unverified"])
        self.assertEqual(saturday["trade_count"], 0)
        self.assertIsNone(saturday["pending"])
        self.assertIsNone(saturday["order"])
        self.assertEqual(saturday["day"], "2027-01-07")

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
        self.assertEqual(before["order"]["side"], "sell")
        # 即使恢复了错误的买入计划，也不得续持或重新买入。
        before["pending"] = state["pending"]
        result = self.update("2027-02-26", before)
        last = result["state"]
        self.assertEqual([t["side"] for t in last["trades"]], ["sell"])
        self.assertIsNone(last["position"])
        self.assertIsNone(last["pending"])
        self.assertIsNone(last["order"])
        for day in ("2027-02-27", "2027-02-28", "2027-03-01"):
            self.assertEqual(self.update(day, last)["state"], last)
        late = self.update("2027-02-27", before)
        self.assertEqual(late["state"]["trade_count"], 1)
        self.assertIn("未卖出", late["markdown"])
        self.assertIsNone(late["state"]["pending"])
        self.assertIsNone(late["state"]["order"])

    def test_final_day_has_no_new_or_delayed_orders(self):
        waiting = self.update("2027-02-24")["state"]
        delayed = self.update("2027-02-26", waiting)["state"]
        self.assertIsNone(delayed["position"])
        self.assertIsNone(delayed["order"])
        before = self.update("2027-02-25", waiting)["state"]
        for order in (None, dict(waiting["order"], day="2027-02-25")):
            final = self.update("2027-02-26", dict(before, order=order))["state"]
            self.assertIsNone(final["order"])
            self.assertEqual(final["trades"], [])
            self.assertIsNotNone(final["position"])

    def test_final_halt_or_limit(self):
        before = self.update("2027-02-25", self.update("2027-02-24")["state"])["state"]
        frozen = self.update("2027-02-26", before, None)["state"]
        self.assertTrue(frozen["unverified"])
        self.assertEqual(frozen["position"], before["position"])
        self.assertEqual(frozen["trades"], [])
        evidence = auction("2027-02-26")
        for item in evidence.values():
            item["open"] = item["lower"]

        def at_limit(*args):
            rows = synthetic("2027-02-26")
            rows["2027-02-26"]["open"] = evidence[args[0]]["lower"]
            return rows
        for effect in (ValueError("停牌"), at_limit):
            with patch.object(bj, "_load", side_effect=effect):
                result = bj.update("2027-02-26", self.cache, before, auction=evidence)
            self.assertIsNotNone(result["state"]["position"])
            self.assertIsNone(result["state"]["pending"])
            self.assertIsNone(result["state"]["order"])
            self.assertEqual(result["state"]["trades"], [])
            self.assertNotIn("顺延", result["markdown"])
            self.assertIn("未卖出", result["markdown"])
            final = self.update("2027-02-28", result["state"])
            self.assertEqual(final["state"], result["state"])
            self.assertIn("未卖出", final["markdown"])


if __name__ == "__main__":
    unittest.main()
