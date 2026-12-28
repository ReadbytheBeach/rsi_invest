"""Verify the PowerPoint package without using any online viewer."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree
from zipfile import ZipFile

import brief


def page(path, n):
    with ZipFile(path) as z:
        root=ElementTree.fromstring(z.read(f"ppt/slides/slide{n}.xml"))
        return " ".join(e.text for e in root.findall(".//{*}t") if e.text)


class BriefTest(unittest.TestCase):
    def test_intention_and_repeatability(self):
        info=brief.opening()
        with TemporaryDirectory() as td:
            a,b=Path(td)/"a.pptx",Path(td)/"b.pptx"
            brief.export(info,a)
            brief.export(info,b)
            self.assertEqual(a.read_bytes(), b.read_bytes())
            self.assertIn("100,000.00",page(a,1))
            for token in ("尚未成交","54.59%","9,609.90","49.44%"):
                self.assertIn(token,page(a,2))
            self.assertIn("50% → 52%",page(a,3))

    def test_all_sides_get_reasons(self):
        info=brief.opening()
        info.update(opening=False)
        snapshot=info["portfolio"]
        snapshot.update(phase="盘后账本", trades=[
            dict(side=side, brief=reason, code=code, name="合成样本", qty=200, auction="竞价",
                 currency="CNY", price=12.18, fees=6.88,weight=.05,pnl=-100.)
            for code,side,reason in [("A","买入","排名第一"),("B","卖出","切换目标"),
                                     ("C","买入","开市竞价通过"),("C","卖出","收市退出")]])
        with TemporaryDirectory() as td:
            file=Path(td)/"sample.pptx"
            brief.export(info,file)
            slide=page(file,2)
            for item in snapshot["trades"]:
                self.assertIn(item["brief"],slide)
            self.assertEqual(slide.count("合成样本"),4)
            snapshot["trades"][0]["brief"]="/home/private"
            with self.assertRaises(ValueError):
                brief.export(info,file)
            self.assertNotIn("/home/",page(file,2))
