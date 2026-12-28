from datetime import datetime
import unittest

import hk_cn as cn


class SouthboundTests(unittest.TestCase):
    def setUp(self):
        self.day = "2026-12-28"
        self.am = datetime(2026, 12, 28, 9, 10, 30, tzinfo=cn.CN)
        self.pm = self.am.replace(hour=18, minute=45)
        self.data = {
            "calendar": "['2026-12-25','全天'],['2026-12-31','下午'],['2027-01-01','全天']",
            "status": {"date": 20261228, "status": [[0, 91005000], [], ["", "111  "],
                                                   42_000_000_000, 0, "3"]},
            "ref": [dict(currencyType="HKD", updateDate="20261228", validDate="20261228",
                         buyPrice=" 0.82", sellPrice=" 0.88")],
        }
        for code, name in cn.CODES.items():
            self.data[code] = [dict(UPDATE_DATE=self.day, SECURITY_CODE=code, SECURITY_TYPE="股票",
                                    ABBR_CN=name, TRADE_FLAG="1")]

    def check(self, now=None):
        return cn.inspect(self.day, now or self.am, self.data)

    def test_censored_balance_and_restrictions(self):
        result = self.check()
        self.assertEqual(result["quota"], 12_600_000_000)
        self.assertTrue(result["quota_is_floor"])
        self.assertEqual(result["quota_time"], self.day + " 09:10:05")
        self.assertEqual(result["eligible_sell"], list(cn.CODES))
        status = self.data["status"]["status"]
        status[4:] = [1_999_999, "2"]
        self.assertEqual(self.check()["quota"], 1_000_000)
        status[2][1] = "011"
        self.assertEqual(self.check()["quota"], 0)
        status[2][1] = "101"
        self.assertFalse(self.check()["eligible_sell"])
        status[2][1] = "110"
        self.assertIsNone(self.check()["quota"])

    def test_fail_closed_and_holiday(self):
        self.assertIsNone(self.check(self.pm)["quota"])
        self.assertIsNone(self.check(self.am.replace(minute=15))["quota"])
        self.assertIsNone(self.check(self.am.replace(minute=13))["quota"])
        self.data["status"]["date"] = 20261224
        self.assertIsNone(self.check()["quota"])
        self.assertEqual(cn.calendar(self.data["calendar"], "2026-12-31"), "下午")
        self.assertIsNone(cn.calendar(self.data["calendar"], "2027-01-04"))
        self.assertFalse(cn.inspect("2026-12-25", self.pm, self.data)["trading_day"])
        missing = cn.inspect(self.day, self.am, {})
        for key in ("trading_day", "quota", "settle_buy", "ref_buy"):
            self.assertIsNone(missing[key])
        self.assertFalse(missing["eligible"])

    def test_rates_and_lists_match_both_dates(self):
        self.data["00700"][0]["UPDATE_DATE"] = "2026-12-24"
        self.data["01810"][0]["TRADE_FLAG"] = "0"
        self.data["ref"].insert(0, dict(self.data["ref"][0], updateDate="20261225", sellPrice="0.89"))
        self.assertFalse(self.check()["eligible"])
        self.assertEqual(self.check()["ref_sell"], .88)
        self.data["ref"].pop()
        self.assertIsNone(self.check()["ref_sell"])

    def test_evening_requires_morning_snapshot(self):
        am = dict(self.check(), sources={})
        self.data["settle"] = [dict(self.data["ref"][0], buyPrice=".851", sellPrice=".850")]
        del self.data["00700"]
        pm = self.check(self.pm)
        self.assertIsNone(pm["quota"])
        cn.merge_morning(pm, dict(am, day="2026-12-24"))
        self.assertIsNone(pm["quota"])
        cn.merge_morning(pm, am)
        self.assertEqual(pm["eligible"], ["01810"])
        self.assertEqual(pm["quota_time"], am["quota_time"])
        self.assertEqual(pm["settle_buy"], .851)
        self.assertEqual(pm["settle_sell"], .850)


if __name__ == "__main__":
    unittest.main()
