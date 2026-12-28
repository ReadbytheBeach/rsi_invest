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

    def test_complete_trade_reasons_fit_alongside_numbers(self):
        info=brief.opening()
        info.update(opening=False)
        trades=[]
        for index,side in enumerate(("买入","卖出","买入","卖出")):
            reason = (f"第{index+1}笔使用封存的目标和仓位信息，按照执行前的计划核对。"
                      "原委托满足对应市场的交易规则，竞价数量也足够。"
                      "已核对当时的限价和实际成交价。")
            trades.append(dict(name=f"合成股票{index}",code=f"TEST{index}",side=side,
                               auction="开盘竞价",price=10.23+index,qty=200,currency="CNY",
                               fees=6.88+index,weight=.05,pnl=-100.,brief="简述备用",reason=reason))
        info["portfolio"]["trades"]=trades
        with TemporaryDirectory() as td:
            file=Path(td)/"multi.pptx"
            brief.export(info,file)
            slide=page(file,2)
            self.assertNotIn("简述备用",slide)
            for item in trades:
                self.assertIn(item["reason"],slide.replace(" ",""))
                self.assertIn(f"{item['price']:.2f} 元",slide)
                self.assertIn(f"费用 {item['fees']:.2f} 元",slide)
            self.assertEqual(slide.count("200 股"),4)
            self.assertNotIn("逐笔复核",page(file,3))
