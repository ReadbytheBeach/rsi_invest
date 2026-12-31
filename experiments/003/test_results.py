"""不需要市场数据的结果复核。"""

import hashlib
import json
from pathlib import Path
import unittest
from xml.etree import ElementTree

import chart
import placebo
import study

HERE = Path(__file__).resolve().parent
RESULT = json.loads((HERE / "summary.json").read_text())


class PublicationTest(unittest.TestCase):
    def test_original_control_is_reproduced(self):
        prior = json.loads((HERE.parent / "001/cycles_summary.json").read_text())
        for key, value in RESULT["books"]["fast"].items():
            if key != "final_held":
                self.assertEqual(prior["stats"]["base"][key], value)
        self.assertEqual(RESULT["sessions"], prior["days"])
        self.assertEqual(RESULT["inputs_sha256"], prior["inputs_sha256"])

    def test_block_counts_and_continuous_capital(self):
        for summary in (RESULT, RESULT["double_slip"]):
            self.assertEqual(study.verdict(summary), summary["pass"])
            e = summary["edge"]
            self.assertEqual(
                e["active"]["n"] + e["paused"]["n"] + e["missing"] + e["pending"],
                len(range(20, summary["sessions"], 5)),
            )
            r = summary["pace"]
            self.assertEqual(r["gains"] + r["losses"] + r["flat"], r["skipped"])
            self.assertEqual(2 * r["closed"] + r["open"], summary["books"]["fast"]["trades"])
            for key, values in summary["books"].items():
                x, y = (summary[part]["books"][key] for part in ("early", "late"))
                self.assertAlmostEqual((1 + x["net"]) * (1 + y["net"]) - 1, values["net"])
                self.assertAlmostEqual(x["fees"] + y["fees"], values["fees"])
                self.assertEqual(x["trades"] + y["trades"], values["trades"])

    def test_random_calendar_is_fixed_before_trading(self):
        data = json.loads((HERE / "placebo.json").read_text())
        schedule = placebo.schedule(RESULT["sessions"])
        self.assertEqual(hashlib.sha256(schedule.tobytes()).hexdigest(), data["calendar_sha256"])
        self.assertEqual(len(schedule), data["n"])
        self.assertTrue(schedule[:, :20].all())
        for day in range(0, schedule.shape[1], 20):
            self.assertTrue((schedule[:, day : day + 20] == schedule[:, day : day + 1]).all())
        for key in ("pause", "joint"):
            self.assertLessEqual(data[key]["both"], min(data[key]["net_ge"], data[key]["dd_le"]))

    def test_chart_roundtrip(self):
        svg = (HERE / "study.svg").read_text()
        ElementTree.fromstring(svg)
        self.assertEqual(svg, chart.render(RESULT))
