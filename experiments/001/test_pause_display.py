"""北交所暂停期间展示预留资金，不延用旧信号或改写历史数据。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree
from zipfile import ZipFile

import allocation
import bj
import brief
import hk
import ledger
import portfolio


def sample(day, paused=False):
    north = dict(ledger.initial(15000), day="2026-12-30" if paused else day,
                 probabilities={"920185.BJ": .48})
    if paused:
        north = bj.suspended(north, day)
    return dict(day=day, main=dict(ledger.initial(50000), day=day), bj=north,
                hk=dict(hk.initial(), day=day, report_day=day), state=ledger.initial())


class PauseDisplayTests(unittest.TestCase):
    def test_first_paused_day_preserves_cash_and_omits_previous_signal(self):
        prior = sample("2026-12-30")
        today = sample("2026-12-31", paused=True)
        saved = deepcopy([prior, today])
        snapshot, trades = portfolio.build(today, [prior])
        self.assertEqual([prior, today], saved)
        self.assertEqual(trades, [])
        self.assertEqual((snapshot["equity"], snapshot["available"]), (100000, 100000))
        market = snapshot["markets"][1]
        self.assertEqual(market["name"], "北交所")
        self.assertTrue(market["paused"])
        self.assertEqual((market["available"], market["weight"], market["held"]), (15000, .15, 0))
        self.assertIn("预留现金", market["position"])
        self.assertIn("暂停", market["reason"])
        self.assertIn("暂停", market["plan"])
        report = portfolio.markdown(snapshot, "allocation.svg")
        self.assertIn("北交所（暂停）", report)
        self.assertIn("15,000.00 元", report)
        for text in ("贝特瑞", "48.00%", "沪深和北交所预测"):
            self.assertNotIn(text, report)
        figure = allocation.render(snapshot)
        self.assertIn("北交所（暂停）", figure)
        self.assertIn("15,000.00", figure)
        self.assertIn("暂停期间不参与下单", figure)

        with TemporaryDirectory() as folder:
            deck = Path(folder) / "sample.pptx"
            brief.export(dict(portfolio=snapshot, opening=False), deck)
            with ZipFile(deck) as z:
                slide = ElementTree.fromstring(z.read("ppt/slides/slide2.xml"))
            text = "".join(slide.itertext())
            self.assertIn("北交所", text)
            self.assertIn("暂停", text)
            self.assertNotIn("贝特瑞", text)

    def test_weekend_stays_paused_and_historical_rows_keep_their_signal(self):
        old, _ = portfolio.build(sample("2026-12-30"), [sample("2026-12-29")])
        self.assertNotIn("paused", old["markets"][1])
        self.assertIn("48.00%", old["markets"][1]["reason"])
        self.assertNotIn("北交所（暂停）", allocation.render(old))
        self.assertIn("沪深和北交所预测", portfolio.markdown(old, "old.svg"))
        weekend, _ = portfolio.build(sample("2027-01-02", True), [sample("2026-12-31", True)])
        self.assertIn("暂停", weekend["markets"][1]["reason"])
        self.assertIn("休市", weekend["markets"][0]["reason"])
