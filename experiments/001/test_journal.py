"""交流只在一个连续表格中追加，历史报告仍可通过旧链接访问。"""
from datetime import date
from pathlib import Path
import re
import unittest


JOURNAL = Path(__file__).resolve().parents[2]/"journal"
BOOK = (JOURNAL/"README.md").read_text()


class JournalTests(unittest.TestCase):
    def test_one_book_and_two_historical_links(self):
        old = {"2026-12-27.md", "2026-12-28.md"}
        self.assertEqual({p.name for p in JOURNAL.glob("*.md")}, old | {"README.md"})
        for name in old:
            stub = (JOURNAL/name).read_text()
            self.assertIn(f"(README.md#{name[:-3]})", stub)
            self.assertNotIn("```", stub)
            self.assertNotIn("|", stub)

    def test_summary_has_one_section_per_date_and_linked_topics(self):
        table = BOOK.split("## 交流摘要\n\n", 1)[1].split("\n\n", 1)[0]
        anchors = {re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")
                   for title in re.findall(r"^#+ (.+)$", BOOK, re.M)}
        days = []
        for line in table.splitlines()[2:]:
            cols = [v.strip() for v in line.split("|")[1:-1]]
            self.assertEqual(len(cols), 4, line)
            self.assertTrue(all(cols), line)
            days.append(date.fromisoformat(cols[0]).isoformat())
            self.assertIn(re.fullmatch(r"\[.+?\]\(#(.+)\)", cols[1])[1], anchors)
        self.assertEqual(days, sorted(days))
        sections = re.findall(r"^## (\d{4}-\d{2}-\d{2})$", BOOK, re.M)
        self.assertEqual(sections, sorted(set(days)))
        self.assertEqual(len(sections), len(set(sections)))
        self.assertGreaterEqual(len(days), 26)
        for section in re.split(r"^## \d{4}-\d{2}-\d{2}$", BOOK, flags=re.M)[1:]:
            self.assertIn("```mermaid", section)
