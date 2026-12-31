"""不依赖行情原件的公开结果一致性检查。"""

import json
from pathlib import Path
import unittest
from xml.etree import ElementTree

import chart
import transfer

HERE = Path(__file__).resolve().parent


def read(name):
    return json.loads((HERE / (name + ".json")).read_bytes())


class PublicationTests(unittest.TestCase):
    def test_chart_matches_primary_and_each_verdict_matches_plan(self):
        svg = (HERE / "transfer.svg").read_text()
        ElementTree.fromstring(svg)
        self.assertEqual(chart.render(read("summary")), svg)
        for name in ("summary", "confirmed", "supplemented"):
            report = read(name)
            self.assertEqual(report["model_sha256"], transfer.PIN)
            self.assertEqual(report["reserve"], 93)
            values = [m for g in report["groups"].values() for m in g.values()]
            self.assertEqual(len(values), 4)
            self.assertEqual(report["candidate"], all(map(transfer.passes, values)))
            for m in values:
                self.assertAlmostEqual(m["graph"] - m["own"], m["delta"])
                self.assertLessEqual(m["pairs"], m["days"] * m["stocks"])
                self.assertLessEqual(m["pairs"], m["signals"])
                self.assertLessEqual(m["signals"], m["possible"])

    def test_supplement_preserves_early_period_and_does_not_change_signals(self):
        first, second, third = [read(k) for k in ("summary", "confirmed", "supplemented")]
        self.assertEqual(first["missing"], second["missing"])
        self.assertEqual(first["missing"], third["missing"])
        for group in ("A", "B"):
            a, b, c = [r["groups"][group] for r in (first, second, third)]
            self.assertEqual(b["2024-25"], c["2024-25"])
            for period in transfer.PERIODS:
                self.assertEqual(a[period]["signals"], b[period]["signals"])
                self.assertEqual(a[period]["signals"], c[period]["signals"])
                self.assertLessEqual(b[period]["pairs"], c[period]["pairs"])
                self.assertLessEqual(c[period]["pairs"], a[period]["pairs"])

    def test_missing_conflicting_and_matching_prices_are_separate(self):
        for name in ("checks", "checks_supplemented"):
            report = read(name)
            for period in ("2024", "2026"):
                rows = report[period]
                categories = ("paired", "yahoo_missing", "reference_missing", "both_missing")
                for field in (*categories, "differences"):
                    self.assertEqual(rows["all"][field], rows["A"][field] + rows["B"][field])
                for group, size in {**report["sample_size"], "all": 200}.items():
                    row = rows[group]
                    self.assertLessEqual(row["differences"], row["paired"])
                    self.assertEqual(sum(row[k] for k in categories), size * row["days"])
        self.assertEqual(read("checks")["2024"], read("checks_supplemented")["2024"])
