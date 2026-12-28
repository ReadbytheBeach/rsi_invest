"""离线验证封存来源、跨日可见性与交易配对。测试流水只存在于内存。"""

from copy import deepcopy
from datetime import date
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import hk
import ledger
from rag_paper import paper_documents


ROOT = Path(__file__).resolve().parents[2]
A, H = "002475.SZ", "1810.HK"
MON, TUE, WED = "2026-12-28", "2026-12-29", "2026-12-30"


def row(day, main=None, south=None):
    return dict(day=day, state=dict(equity=100000), main=main or dict(ledger.initial(50000), day=day),
                bj=dict(ledger.initial(15000), day=day),
                hk=south or dict(hk.initial(), day=day, report_day=day))


def step(state, day, price):
    q = dict(day=day, open=price, volume=10000, prev_close=10, upper=11, lower=9)
    bar = dict(open=price, close=10, volume=50000, prev_close=10, auction=q)
    return ledger.step(state, day, {A: bar}, {})


class PaperTests(unittest.TestCase):
    def setUp(self):
        self.seed = json.loads((ROOT/"paper/2026-12-27.json").read_bytes())
        self.opening = json.loads((ROOT/"reports/2026-12-28-preopen.json").read_bytes())

    def test_initial_vs_preopen_and_provenance(self):
        frozen = deepcopy([self.seed, self.opening])
        docs = paper_documents([self.seed], self.opening)
        self.assertEqual(frozen, [self.seed, self.opening])
        self.assertEqual(paper_documents([self.seed]), [d for d in docs if d["available"] < MON])
        self.assertEqual(len({d["id"] for d in docs}), len(docs))
        self.assertFalse(any(d["kind"] == "trade" for d in docs))
        for d in docs:
            self.assertIn(d["day"], d["text"])
            self.assertIn(d["code"], d["text"])
            self.assertTrue(all((ROOT/s).is_file() for s in d["sources"]))
        plans = {d["market"]: d for d in docs if d["kind"] == "plan"}
        self.assertEqual(set(plans), {"沪深", "北交所", "港股通"})
        self.assertIn("200 股", plans["沪深"]["text"])
        self.assertIn("48.00%", plans["北交所"]["text"])
        south = plans["港股通"]
        self.assertEqual((south["available"], south["code"], south["prob"]), (MON, H, .40338376))
        for s in ("盘前", "小米集团", "40.34%", "未超过 50% 门槛", "未安排新买入"):
            self.assertIn(s, south["text"])
        self.assertEqual(paper_documents([], self.opening)[-1]["code"], H)
        with self.assertRaises(ValueError):
            paper_documents([], dict(self.opening, trade_count=1))

    def test_missing_auction_and_untrusted_fields(self):
        today = row(MON)
        today.update(details="外部正文", own={"notes": ["对照数据"]},
                     portfolio={"trades": ["回测数据"]}, observations={"news": "未核消息"})
        with patch.object(Path, "read_bytes", side_effect=AssertionError):
            docs = paper_documents([self.seed, today])
        miss, = [d for d in docs if d["available"] == MON]
        self.assertIn("缺少有效开盘竞价快照", miss["text"])
        self.assertEqual(miss["prob"], self.seed["signals"][A])
        for word in ("外部正文", "对照数据", "回测数据", "未核消息", "49.44%"):
            self.assertNotIn(word, str(docs))

    def test_sealed_probability_and_matched_result(self):
        plans = ledger.step(ledger.initial(50000), MON, {A: dict(close=10)}, {A: .54})
        bought, before = step(plans, TUE, 10), dict(row(MON, plans), signals={A: .54})
        sold = step(bought, WED, 10.3)
        rows = [before, dict(row(TUE, bought), signals={A: .15}), row(WED, sold)]
        docs = paper_documents(rows)
        self.assertEqual(paper_documents(rows[:-1]), [d for d in docs if d["available"] < WED])
        buy, sale = [d for d in docs if d["kind"] == "trade"]
        self.assertEqual(buy["prob"], .54)
        self.assertNotIn("pnl", buy)
        self.assertIn("54.00%", buy["text"])
        self.assertNotIn("15.00%", buy["text"])
        self.assertEqual(sale["prob"], .54)
        self.assertEqual(sale["pnl"], round(sold["cash"] - plans["cash"], 2))
        self.assertIn("未超过 50%", sale["text"])
        self.assertIn("配对净盈亏", sale["text"])
        self.assertEqual(len(sale["sources"]), 3)
        with self.assertRaises(ValueError):
            paper_documents(rows[::-1])

    def test_hk_requires_actual_settlement_not_due_date(self):
        for price in (24, 26):
            prior = row(MON)
            prior["hk"].update(next=TUE, target=H, scores={H: .56})
            sold = row(TUE)
            for side, px, slot in (("buy", 25, "open"), ("sell", price, "close")):
                hk._book(sold["hk"], date.fromisoformat(TUE), H, side, px, .85, slot)
            due = sold["hk"]["unsettled"][-1]["due"]
            self.assertEqual(due, "2027-01-04")
            stale = row(due, south=dict(sold["hk"], unsettled=[], unverified=True))
            still_due = row(due, south=dict(sold["hk"], report_day=due, day=due))
            unpaid = row(due, south=dict(still_due["hk"], unsettled=[]))
            late = "2027-01-05"
            released = hk.simulate(sold["hk"], date.fromisoformat(late), {}, {}, {}, {})
            for pending in (stale, still_due, unpaid):
                rows = [prior, sold, pending]
                docs = paper_documents(rows)
                self.assertFalse(any("pnl" in d or "rate" in d for d in docs))
                buy, sale = [d for d in docs if d["kind"] == "trade"]
                self.assertIn("待交收", sale["text"])
                for token in ("到账", "利润", "盈亏", "收益率"):
                    self.assertNotIn(token, sale["text"])
                complete = paper_documents(rows + [row(late, south=released)])
                self.assertEqual(docs, [d for d in complete if d["available"] < late])
                result, = [d for d in complete if "pnl" in d]
                self.assertEqual((result["available"], result["prob"]), (late, buy["prob"]))
                self.assertEqual(result["pnl"], round(released["cash"] - 35000, 2))
                self.assertIn(f"paper/{late}.json", result["sources"])

    def test_policy_veto_and_weekend_do_not_duplicate(self):
        friday = row("2027-01-08")
        rule = dict(code=A, probability=.51, threshold=.52, blocked=True, reason="公告覆盖不足，暂缓买入")
        friday["main"].update(entry_rule=rule)
        review = dict(threshold=.52, n=5, reason="近 20 个自然日确认 5 笔，新开仓需高于 52%。")
        event = dict(code="920593.BJ", day="2027-01-07", kind="不可抗力风险", title="未核实正文")
        friday["policy"] = dict(shock=True, fallen=6, checked=["920593.BJ"], events=[event],
                                review={"沪深": review})
        weekend = dict(friday, day="2027-01-09", policy=dict(friday["policy"], shock=False))
        docs = paper_documents([friday, weekend])
        self.assertEqual(docs, paper_documents([friday]))
        self.assertEqual(len(docs), 4)
        self.assertNotIn("未核实正文", str(docs))
        for word in ("公告覆盖不足", "不可抗力风险", "暂停", "52%"):
            self.assertIn(word, str(docs))

    def test_hk_can_settle_one_pair_while_another_trade_is_pending(self):
        prior = row(MON)
        prior["hk"].update(next=TUE, target=H, scores={H: .56})
        sold = row(TUE)
        hk._book(sold["hk"], date.fromisoformat(TUE), H, "buy", 25, .85, "open")
        hk._book(sold["hk"], date.fromisoformat(TUE), H, "sell", 26, .85, "close")
        due = sold["hk"]["unsettled"][-1]["due"]
        sold["hk"].update(next=due, target=H, scores={H: .57})
        current = date.fromisoformat(due)
        latest = hk.simulate(sold["hk"], current, {}, {}, {}, {})
        hk._book(latest, current, H, "buy", 24, .85, "open")
        latest.update(unverified=True, target=None)
        docs = paper_documents([prior, sold, row(due, south=latest)])
        result, = [d for d in docs if "pnl" in d]
        self.assertEqual((result["available"], result["prob"]), (due, .56))
        self.assertIn("确认交收", result["text"])


if __name__ == "__main__":
    unittest.main()
