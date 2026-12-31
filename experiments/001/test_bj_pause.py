"""暂停是真实配置下的交易边界，独立于假设恢复后的日历测试。"""

from copy import deepcopy
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

import auction
import bj
import brief
import daily
import decisions
import hk
import ledger
import notices
import portfolio
import rag_paper

DAY = "2026-12-31"
NORTH = "920185.BJ"
MAIN = "002475.SZ"


def old():
    state = ledger.step(
        ledger.initial(15000), "2026-12-30", {NORTH: dict(close=10)}, {NORTH: 0.9}, bj.LIMITS
    )
    return dict(state, probabilities={NORTH: 0.9}, entry_rule=dict(day=state["day"], blocked=False))


class PauseTests(unittest.TestCase):
    def test_frozen_cash_reaches_final_day_without_market_data(self):
        prior = old()
        before = deepcopy(prior)
        self.assertTrue(prior["order"])
        self.assertFalse(bj.paused(prior["day"]))
        self.assertTrue(bj.paused(date.fromisoformat(DAY)))
        with (
            TemporaryDirectory() as td,
            patch.object(bj, "_load", side_effect=AssertionError),
            patch.object(ledger, "step", side_effect=AssertionError),
        ):
            state = prior
            for day in (DAY, "2027-01-01", "2027-01-04", "2027-02-26", bj.FINAL):
                result = bj.update(day, Path(td), state)
                state = result["state"]
                self.assertTrue(state["paused"])
                self.assertFalse(state.get("unverified"))
                self.assertEqual(
                    (state["equity"], state["cash"], state["trade_count"]), (15000, 15000, 0)
                )
                for key in ("order", "pending", "probabilities", "entry_rule", "trades"):
                    self.assertFalse(state.get(key))
                self.assertIn("暂停交易", result["markdown"])
        self.assertEqual(prior, before)
        self.assertEqual(state["day"], bj.EXIT)
        self.assertTrue(bj._session(date.fromisoformat(DAY)))
        self.assertEqual(daily.ready(date(2027, 1, 1)), DAY)
        row = dict(
            day=daily.END,
            main=dict(day=bj.EXIT),
            hk=dict(day=bj.EXIT),
            bj=state,
            state=dict(equity=100000),
        )
        self.assertEqual(daily.return_target(row)["status"], "未达标")

    def test_no_forced_sale_or_erased_assets(self):
        position = dict(code=NORTH, qty=100, mark=10, day="2026-12-30")
        held = dict(old(), cash=14000, position=position)
        after = bj.suspended(held, DAY)
        self.assertIsNone(after["order"])
        self.assertEqual(after["position"], position)
        self.assertTrue(after["unverified"])
        self.assertEqual((after["cash"], after["equity"]), (14000, 15000))

    def test_announcement_and_auction_scope(self):
        self.assertIn("bj920185", auction.quote_url("2026-12-30"))
        self.assertNotIn("bj920185", auction.quote_url(DAY))
        self.assertIn("sz002475", auction.quote_url(DAY))
        now = datetime(2026, 12, 31, 18, 42, tzinfo=notices.CN)
        with (
            patch.object(notices, "datetime") as clock,
            patch.object(notices, "get", side_effect=OSError),
        ):
            clock.now.return_value = now
            clock.combine.side_effect = datetime.combine
            data = notices.observe(DAY, Path("."))
        self.assertEqual(set(data["unknown"]), set(ledger.LIMITS))

    def test_legacy_bj_plan_cannot_enter_policy_review_or_recommendation(self):
        today = ledger.step(ledger.initial(50000), DAY, {MAIN: dict(close=10)}, {MAIN: 0.53})
        row = dict(
            day=DAY,
            main=today,
            own=deepcopy(today),
            bj=dict(old(), day=DAY),
            hk=dict(
                hk.initial(), day=DAY, report_day=DAY, target="1810.HK", scores={"1810.HK": 0.6}
            ),
            changes={},
            signals={MAIN: 0.53},
            state=ledger.initial(),
        )
        alerts = dict(checked=list(decisions.UNIVERSE), events=[dict(code=NORTH)])
        decisions.assess(row, [], alerts)
        self.assertTrue(row["main"]["order"])
        self.assertEqual(row["hk"]["target"], "1810.HK")
        self.assertFalse(row["bj"]["order"])
        self.assertNotIn("bj", row["policy"]["actions"])
        self.assertNotIn("北交所", row["policy"]["review"])
        self.assertEqual(row["policy"]["events"], [])
        self.assertIn("9 / 9 只沪深", decisions.summary(row))
        self.assertIn("暂停交易", rag_paper._plan(row, "bj")["text"])
        self.assertFalse(rag_paper._miss(row, dict(bj=old()), "bj"))
        p, _ = portfolio.build(row, [])
        with TemporaryDirectory() as td:
            dest = Path(td) / "test.pptx"
            brief.export(dict(portfolio=p, policy=row["policy"], opening=False), dest)
            with ZipFile(dest) as deck:
                texts = [
                    "".join(
                        ElementTree.fromstring(deck.read(f"ppt/slides/slide{i}.xml")).itertext()
                    )
                    for i in range(1, 4)
                ]
            for text in texts:
                self.assertIn("暂停", text)
            self.assertIn("9 / 9", texts[-1])
            self.assertNotIn("北交所  0 笔", texts[-1])
