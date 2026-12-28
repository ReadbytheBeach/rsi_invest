"""验证公开标题筛选边界。全部使用合成数据，不联网、不写盘。"""

from datetime import datetime, timedelta
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import notices as n


class AnnouncementTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 28, 18, 42, tzinfo=n.CN)
        self.start = self.now.date() - timedelta(days=6)
        self.row = dict(secCode="920593", orgId="test", secName="鼎智科技", announcementId="1234",
                        announcementTime=int(self.now.timestamp() * 1000),
                        announcementTitle="关于公司遭受自然灾害影响的公告",
                        adjunctUrl="finalpage/2026-12-28/1234.PDF")
        self.payload = dict(announcements=[self.row], totalAnnouncement=1,
                            totalRecordNum=1, hasMore=False)

    def read(self):
        return n.inspect_rows("920593.BJ", "test", self.payload, self.start, self.now)

    def test_event_is_traceable_and_sanitized(self):
        events, proof = self.read()
        self.assertEqual(events, [dict(code="920593.BJ", day="2026-12-28", kind="灾害事故风险",
                                        source="https://static.cninfo.com.cn/" + self.row["adjunctUrl"])])
        self.assertNotIn(self.row["announcementTitle"], json.dumps([events, proof], ensure_ascii=False))
        self.assertEqual(n.classify("因不可抗力导致合同履行中断"), "不可抗力风险")
        self.assertEqual(n.classify("子公司被责令停产的公告"), "责令停产停业风险")

    def test_ambiguous_titles_are_unknown(self):
        for title in ("厂区火灾后已恢复生产", "关于未被责令停产的澄清", "洪灾捐赠", "停产检修公告"):
            self.row["announcementTitle"] = title
            self.assertIsNone(self.read()[0])
        self.row["announcementTitle"] = "股东大会决议公告"
        self.assertEqual(self.read()[0], [])

    def test_cutoff_code_and_incomplete_response(self):
        for key, bad in (("secCode", "002475"), ("orgId", "wrong"), ("secName", "其他公司"),
                         ("adjunctUrl", "https://example.org"),
                         ("announcementTime", int(self.now.timestamp() * 1000) + 1000)):
            with patch.dict(self.row, {key: bad}), self.assertRaises(ValueError):
                self.read()
        self.payload["hasMore"] = True
        with self.assertRaises(ValueError):
            self.read()
        self.payload.update(announcements=None, totalAnnouncement=0, totalRecordNum=0, hasMore=False)
        self.assertEqual(self.read(), ([], []))

    def test_window_starts_six_days_earlier(self):
        for age in (6, 7):
            earlier = self.now - timedelta(days=age)
            self.row.update(announcementTime=int(earlier.timestamp() * 1000),
                            adjunctUrl=f"finalpage/{earlier.date()}/1234.PDF")
            if age == 6:
                self.assertEqual(self.read()[0][0]["day"], "2026-12-22")
            else:
                with self.assertRaises(ValueError):
                    self.read()

    @patch("notices.get", side_effect=OSError)
    def test_no_backfill_and_unreachable(self, download):
        for minute in (45, 42):
            with patch.object(n, "datetime", wraps=datetime) as clock:
                clock.now.return_value = self.now.replace(minute=minute)
                result = n.observe("2026-12-28", Path("."))
            self.assertEqual(result["checked"], [])
            self.assertEqual(result["events"], [])
            self.assertEqual(result["unknown"], list(n.NAMES))
        download.assert_called_once_with(n.INDEX)


if __name__ == "__main__":
    unittest.main()
