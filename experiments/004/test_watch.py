"""前瞻准入、封存、缺失、逐日评价都只用合成报价。"""

from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import chart
import quotes
import screen
import watch004 as watch

START = datetime.fromisoformat("2026-12-31T17:30:00+08:00")


def data(n=199, up=True):
    bar = [100, 105, 99, 105] if up else [100, 101, 98, 99]
    return dict(
        bars={s: bar for s in screen.CODES[:n]}, missing=screen.CODES[n:], conflicts=[], excluded=[]
    )


class Watch(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)

    def run_day(self, now=START, rows=None, delay=1):
        with patch.object(quotes, "collect", return_value=rows or data()) as fetch:
            packet = watch.collect(self.cache, now, lambda tz: now + timedelta(seconds=delay))
            return packet, fetch.call_count

    def test_session_and_end_time(self):
        for d in (-1, 1, 2, 3, 58, 60):
            self.assertEqual(self.run_day(START + timedelta(days=d)), (None, 0))
        for seconds in (-1, 3600):
            self.assertEqual(self.run_day(START + timedelta(seconds=seconds)), (None, 0))
        with self.assertRaises(ValueError):
            self.run_day(delay=3600)
        self.assertFalse(list(self.cache.rglob("*.json")))
        self.assertEqual(self.run_day()[1], 1)

    def test_immutable_and_bad_digest(self):
        result, n = self.run_day()
        self.assertEqual(n, 1)
        self.assertEqual(len(result["plan"]["picks"]), 5)
        self.assertEqual(self.run_day(rows=data(1)), (result, 0))
        path = self.cache / "watch004/2026-12-31.json"
        packet = json.loads(path.read_bytes())
        packet["record"]["plan"]["picks"].clear()
        path.write_text(json.dumps(packet))
        self.assertIn(watch.NO_DATA, watch.note(self.cache, "2026-12-31"))
        with self.assertRaises(ValueError):
            self.run_day()
        packet["sha256"] = watch.digest(packet["record"])
        path.write_text(json.dumps(packet))
        self.assertIn(watch.NO_DATA, watch.note(self.cache, "2026-12-31"))

    def test_only_next_session_and_no_lookahead(self):
        result, _ = self.run_day()
        code = result["plan"]["picks"][0]["code"]
        first = watch.note(self.cache, "2026-12-31")
        self.assertIn(screen.NAMES[code], first)
        self.assertIn("休市", watch.note(self.cache, "2027-01-01"))
        following = data(up=False)
        following["bars"][code] = [100, 105, 99, 105]
        self.run_day(START + timedelta(days=4), following)
        second = watch.note(self.cache, "2027-01-04")
        self.assertIn("+6.00 个百分点", second)
        self.assertIn("1 个可评分日", second)
        self.assertEqual(watch.note(self.cache, "2026-12-31"), first)
        self.run_day(START + timedelta(days=6))
        self.assertIn("不补评", watch.note(self.cache, "2027-01-06"))

    def test_bad_coverage_or_no_pick(self):
        self.run_day(rows=data(159))
        self.assertIn("有效样本不足", watch.note(self.cache, "2026-12-31"))
        self.run_day(START + timedelta(days=4), data(up=False))
        self.assertIn("没有符合", watch.note(self.cache, "2027-01-04"))
        with self.assertRaises(ValueError):
            self.run_day(START + timedelta(days=5), dict(data(), missing=screen.CODES))
        self.assertIn(watch.NO_DATA, watch.note(self.cache, "2027-01-05"))

    def test_last_day_is_only_for_grading(self):
        end = START.replace(year=2027, month=2, day=26)
        self.run_day(end - timedelta(days=1))
        packet, _ = self.run_day(end)
        self.assertFalse(packet["plan"]["picks"])
        self.assertIn("1 个可评分日", watch.note(self.cache, "2027-02-26"))
        self.assertIn("1 个可评分日", watch.note(self.cache, "2027-02-28"))

    def test_coverage_reconciles_and_originals_are_separate(self):
        import fetch

        self.assertEqual(len(fetch.STOCKS), 9)
        self.assertTrue(set(fetch.STOCKS).isdisjoint(screen.CODES))
        path = Path(__file__).parent
        summary = json.loads((path / "summary.json").read_bytes())
        audit = json.loads((path / "quality.json").read_bytes())
        self.assertEqual(audit["data_sha256"], summary["data_sha256"])
        for k, info in audit["periods"].items():
            period = summary["periods"][k]
            self.assertEqual(info["available"], (period["possible"] + 1) * len(screen.CODES))
            self.assertEqual(
                info["available"],
                sum(info[x] for x in ("conflict", "invalid", "matched", "missing")),
            )
            self.assertLessEqual(period["scored"], period["selected"])
            self.assertLessEqual(period["positive"], period["days"])

    def test_pharma_panel_shows_all_four_even_on_an_empty_list(self):
        packet, _ = self.run_day(rows=data(up=False))
        before = watch.digest(packet)
        self.assertFalse(packet["plan"]["picks"])
        self.assertEqual(
            set(watch.DRUG_RESEARCH) | set(watch.SERVICES), set(screen.GROUPS["医药研发参照"])
        )
        self.assertEqual((len(watch.DRUG_RESEARCH), len(watch.SERVICES)), (4, 2))
        text = watch.note(self.cache, "2026-12-31")
        self.assertIn("AI 药物研发", text)
        self.assertIn("HLX3901", text)
        self.assertIn("HDM1013", text)
        for code in watch.DRUG_RESEARCH:
            self.assertIn(f"| {code[:6]} {screen.NAMES[code]} |", text)
        for code in watch.SERVICES:
            self.assertNotIn(f"| {code[:6]} {screen.NAMES[code]} |", text)
            self.assertIn(screen.NAMES[code], text)
        self.assertEqual(watch.digest(watch.read(self.cache / "watch004", START.date())), before)
        self.assertNotIn("HLX3901", watch.note(self.cache, "2027-01-01"))

    def test_pharma_complete_groups_only(self):
        rows = data(up=False)
        for code in watch.DRUG_RESEARCH:
            rows["bars"][code] = [100, 103, 98, 102]
        self.run_day(rows=rows)
        text = watch.note(self.cache, "2026-12-31")
        self.assertIn("组间差额 +3.00 个百分点", text)
        self.assertIn("入选", text)
        for offset, code in enumerate(("000963.SZ", "300347.SZ"), 4):
            rows = data()
            rows["bars"].pop(code)
            rows["missing"].append(code)
            now = START + timedelta(days=offset)
            self.run_day(now, rows)
            text = watch.note(self.cache, now.date().isoformat())
            self.assertIn("数据不足，跳过组间比较", text)
            self.assertNotIn("组间差额", text)
            self.assertIn("缺数据", text)

    def test_pharma_respects_coverage_and_calendar(self):
        self.run_day(rows=data(159))
        for day in ("2026-12-30", "2026-12-31", "2027-01-01", "2027-01-04"):
            self.assertNotIn("组间差额", watch.note(self.cache, day))
            self.assertNotIn("HDM1013", watch.note(self.cache, day))

    def test_published_chart(self):
        path = Path(__file__).parent
        summary = json.loads((path / "summary.json").read_bytes())
        self.assertEqual(summary["pool_sha256"], screen.PIN)
        self.assertEqual(chart.render(summary), (path / "watch.svg").read_text())
