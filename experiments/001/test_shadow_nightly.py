"""实验 003 仅在临时目录复验。替代评价模块和发布端，不联网。"""

from copy import deepcopy
from datetime import datetime
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import daily

ROOT = Path(__file__).resolve().parents[2]
spec = spec_from_file_location("nightly", ROOT / "ops/nightly.py")
nightly = module_from_spec(spec)
with patch.dict(os.environ, PAPER_CACHE="."), patch.object(sys, "path", sys.path.copy()):
    spec.loader.exec_module(nightly)

DAY = "2026-12-31"
NOW = datetime.fromisoformat(DAY + "T18:45:00+08:00")
NOTE = "## 影子复验\n\n[两项观察](../experiments/003/README.md)"
RESULT = dict(day=DAY, version="003.1", private="仅供本地复查")


class ShadowNightly(unittest.TestCase):
    def setUp(self):
        self.cache = Path(self.enterContext(TemporaryDirectory()))
        self.folder = self.cache / "days" / DAY
        self.side = self.folder / "shadow003.json"
        self.prev = json.loads((ROOT / "paper" / (daily.ZERO + ".json")).read_bytes())
        self.row = dict(self.prev, day=DAY, weekly=True)
        for row in (self.prev, self.row):
            daily.write(self.cache / "days" / row["day"] / "row.json", json.dumps(row))
        self.shadow = Mock()
        self.shadow.review.return_value = RESULT
        self.shadow.markdown.return_value = NOTE
        self.enterContext(patch.dict(sys.modules, shadow003=self.shadow))
        self.enterContext(patch.object(nightly, "CACHE", self.cache))
        self.enterContext(patch.object(nightly, "add_review"))
        self.enterContext(patch.object(daily.brief, "export"))
        self.publish = self.enterContext(patch.object(nightly, "publish", return_value="mock"))

    def test_only_markdown_changes(self):
        baseline = self.cache / "baseline"
        expected = daily.render(deepcopy(self.row), [deepcopy(self.prev)], baseline)

        def review(rows):
            self.assertEqual(rows, [self.prev, self.row])
            rows[-1]["main"]["cash"] = -1
            rows[0]["state"]["equity"] = -1
            return RESULT

        self.shadow.review.side_effect = review
        nightly.execute(DAY, "scheduled", NOW, prepare_only=True)
        self.assertEqual(json.loads(self.side.read_bytes()), RESULT)
        self.assertEqual(json.loads((self.folder / "row.json").read_bytes()), self.row)
        self.assertEqual(
            (self.cache / "live.json").read_text(), json.dumps(expected, ensure_ascii=False)
        )
        for name in nightly.files(DAY, True):
            self.assertNotIn("shadow003", name)
            if name.endswith(".pptx"):
                continue
            if name.endswith(".md"):
                content = (self.folder / name).read_text()
                self.assertEqual(content.count("两项观察"), 1)
                self.assertNotIn(RESULT["private"], content)
                link = "../../" if "/weekly/" in name else "../"
                self.assertIn(f"]({link}experiments/003/README.md)", content)
            else:
                self.assertEqual((self.folder / name).read_bytes(), (baseline / name).read_bytes())

    def test_resume_and_publication_do_not_repeat_review(self):
        with patch.object(daily, "render", side_effect=OSError), self.assertRaises(OSError):
            nightly.execute(DAY, "scheduled", NOW)
        original = self.side.read_bytes()
        with patch.object(daily, "render", return_value={}):
            nightly.execute(DAY, "scheduled", NOW)
        self.publish.assert_not_called()
        for hour in (19, 21):
            nightly.execute(DAY, "scheduled", NOW.replace(hour=hour))
        self.shadow.review.assert_called_once()
        self.publish.assert_called_once()
        self.assertEqual(self.side.read_bytes(), original)

    def test_bad_seal_does_not_get_replaced(self):
        for invalid in (dict(RESULT, day=daily.ZERO), dict(RESULT, version="003.0")):
            saved = json.dumps(invalid)
            self.side.write_text(saved)
            self.assertEqual(
                nightly.shadow_note(self.row, [], self.folder), nightly.SHADOW_UNAVAILABLE
            )
            self.assertEqual(self.side.read_text(), saved)
        self.shadow.review.assert_not_called()
        self.shadow.markdown.assert_not_called()

    def test_failed_review_still_prepares_report(self):
        self.shadow.review.side_effect = ValueError("私有诊断")
        nightly.execute(DAY, "scheduled", NOW)
        report = (self.folder / "reports/latest.md").read_text()
        self.assertIn(nightly.SHADOW_UNAVAILABLE, report)
        self.assertNotIn("私有诊断", report)
        self.assertTrue((self.folder / "prepared").exists())
        self.assertFalse(self.side.exists())

    def test_unsafe_summary_cannot_block_publication(self):
        self.shadow.markdown.return_value = "PRIVATE KEY"
        self.assertEqual(nightly.shadow_note(self.row, [], self.folder), nightly.SHADOW_UNAVAILABLE)
        self.assertFalse(self.side.exists())

    def test_seed_and_pre_start_skip(self):
        with (
            patch.object(nightly, "ROOT", self.cache / "copy"),
            patch.object(nightly, "files", return_value=[]),
        ):
            nightly.execute(daily.ZERO, "seed", NOW)
            nightly.execute(DAY, "seed", NOW)
            earlier = dict(self.prev, day="2026-12-30")
            daily.write(self.cache / "days" / earlier["day"] / "row.json", json.dumps(earlier))
            nightly.execute(earlier["day"], "scheduled", NOW, prepare_only=True)
        self.shadow.review.assert_not_called()

    def test_actual_rule_marks_revised_inputs_without_editing_old_decisions(self):
        with patch.dict(sys.modules):
            del sys.modules["shadow003"]
            history = [
                json.loads((ROOT / "paper" / f"2026-12-{d}.json").read_bytes())
                for d in (27, 28, 29, 30)
            ]
            row = dict(history[-1], day=DAY, status="缺少行情")
            note = nightly.shadow_note(row, history, self.folder)
            self.assertIn("当日数据待核", note)
            self.assertNotIn("历史输入发生变化", note)
            old = self.side.read_bytes()
            tomorrow = dict(row, day="2027-01-01")
            target = self.cache / "days" / tomorrow["day"]
            history[-1]["main"]["equity"] += 1.0
            new = nightly.shadow_note(tomorrow, history + [row], target)
            self.assertIn("历史输入发生变化", new)
            self.assertIn("休市，无新判断", new)
            self.assertEqual(old, self.side.read_bytes())
            self.assertEqual(nightly.shadow_note(tomorrow, history + [row], target), new)
