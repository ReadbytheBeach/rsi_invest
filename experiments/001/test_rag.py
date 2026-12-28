"""隔离运行，禁止下载模型或触碰运行中的索引。"""
import copy
import json
from pathlib import Path
import tempfile
import unittest

import rag
import rag_build as rb
import rag_paper as rp


class Retrieval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.path = Path(tmp.name) / rag.INDEX
        cls.seed = json.loads((rb.ROOT / f"paper/{rb.SEED}.json").read_bytes())
        cls.preview = rb.review(cls.path, [cls.seed], rb.FIRST, None)

    def ask(self, q, **kwargs):
        return rag.answer(self.path, q, generate=None, **kwargs)

    def test_signal_selection_and_paired_outcome(self):
        result = self.ask("立讯精密 54.59％ 相近信号")
        self.assertEqual(result["hits"], self.preview["hits"])
        hits = result["hits"]
        self.assertEqual([d["day"] for d in hits[:3]], ["2024-10-15", "2024-11-20", "2025-01-03"])
        self.assertEqual([d["up"] for d in hits[:3]], [0, 1, 0])
        self.assertEqual(hits[3]["pnl"], -465.28)
        self.assertIn("净亏 465.28 元 [4]", result["answer"])
        self.assertEqual(self.ask("002475.SZ 相近信号")["hits"], hits)
        self.assertEqual(self.ask("002475 54.588% 相近信号")["hits"], hits)

    def test_filter_before_ranking(self):
        q = "002475 2024-11-20 历史预测"
        self.assertFalse(self.ask(q, asof="2024-11-21")["hits"])
        self.assertEqual(len(self.ask("截至2024-11-22 " + q)["hits"]), 1)
        self.assertEqual(len(self.ask(q, asof="2024-11-25")["hits"]), 2)
        self.assertEqual(self.ask(q, asof="2030-01-01")["asof"], rb.FIRST)
        self.assertFalse(self.ask("港股通 为什么没买", asof=rb.SEED)["hits"])
        self.assertFalse(self.ask("北交所 风险", asof=rb.SEED)["hits"])

    def test_own_account_separate_from_replay(self):
        self.assertFalse(self.ask("立讯精密 成交")["hits"])
        self.assertFalse(self.ask("立讯精密 54.59% 为什么没买")["hits"])
        self.assertIn("小米", self.ask("港股通 40.34% 为什么没买")["answer"])
        self.assertFalse(self.ask("港股通 逐笔盈亏")["hits"])
        self.assertIn("35,000.00 元", self.ask("港股通 总收益")["answer"])
        self.assertIn("100,000.00 元", self.ask("本期累计盈亏")["answer"])
        self.assertEqual(self.ask("账户资金占比")["hits"][0]["kind"], "balance")
        replay = self.ask("立讯精密 历史回放")["hits"]
        self.assertEqual([d["pnl"] for d in replay], [-465.28, 585.23, -78.38])
        self.assertTrue(all(h["kind"] == "replay" for h in replay))
        self.assertIn("40.34%", self.ask("港股通 为什么没买")["answer"])
        self.assertIn("48.00%", self.ask("920185.BJ 未买")["answer"])
        self.assertEqual(self.ask("01810 没买")["hits"][0]["code"], "1810.HK")
        self.assertEqual(self.ask("北交所 风险")["hits"][0]["kind"], "rule")
        self.assertIn("49.44%", self.ask("敏感性检验")["answer"])

    def test_no_substitution(self):
        for q in ("股票茅台为什么没买", "2026-12-28 茅台为什么没买", "港股 美团 为什么没买",
                  "港股 昨天没买", "999999 成交", "002475.HK", "腾讯 立讯精密 预测",
                  "立讯精密 99% 相近", "小米 40% 相似", "002475 -1% 相近信号", "A", "上海和巴黎天气"):
            self.assertFalse(self.ask(q)["hits"], q)
        for q in (" ", "股"*101):
            with self.assertRaises(ValueError):
                self.ask(q)

    def test_constrained_generation(self):
        q = "立讯精密 54.59% 相近信号"
        def check(prompt, choices):
            self.assertIn("465.28", prompt)
            self.assertIn("2025-01-03", prompt)
            self.assertNotIn(q, prompt)
            return choices[-1]
        valid = rag.answer(self.path, q, generate=check)
        self.assertIn("Qwen3", valid["mode"])
        self.assertIn("行业环境", valid["answer"])
        def timeout(*_):
            raise TimeoutError
        for bad in (lambda *_: "收益确定", timeout):
            self.assertEqual(self.ask(q), rag.answer(self.path, q, generate=bad))

    def test_settlement_supersedes_sale_only_when_visible(self):
        sold, due = "2026-12-29", "2027-01-04"
        sale = dict(day=sold, available=sold, code="1810.HK", market="港股通", kind="trade",
                    id=f"paper:{sold}:hk:sell", text="卖款待交收。", prob=None, sources=["paper/sale.json"])
        confirmed = dict(sale, day=due, available=due, sold_on=sold, text="卖款确认交收，盈亏已核。",
                         pnl=5, id=f"paper:{due}:hk:settled:{sold}")
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/rag.INDEX
            rag.build(path, [sale, confirmed], rb.portfolio.STOCKS, due)
            q = f"港股通 {sold} 卖出"
            self.assertEqual(rag.answer(path, q, asof=sold, generate=None)["hits"], [sale])
            self.assertFalse(rag.answer(path, q+"盈亏", asof=sold, generate=None)["hits"])
            for query in [q, q+"盈亏", "小米 卖出", "港股通 成交"]:
                self.assertEqual(rag.answer(path, query, generate=None)["hits"], [confirmed])

    def test_quote_coverage_cannot_explain_a_veto(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            folder = home/"auctions"/rb.FIRST
            folder.mkdir(parents=True)
            record = dict(day=rb.FIRST, time="09:10:00", stage="pre", items={},
                          errors=["0700.HK RemoteDisconnected", "1810.HK 不得导出原始错误"])
            (folder/"pre.json").write_text(json.dumps(record))
            gaps = rp.quote_gaps(home, rb.FIRST, pre_only=True)
            self.assertEqual(len(gaps), 2)
            self.assertNotIn("原始错误", str(gaps))
            self.assertEqual(gaps[0]["reason"], "报价连接中断")
            self.assertFalse(rp.quote_gaps(home, "2027-01-02"))
            path = home/rag.INDEX
            docs = rp.gap_documents(rb.FIRST, gaps, "journal/README.md#0910-港股通采集检查")
            rb.rebuild(path, [self.seed], rb.FIRST, intraday=docs)
            self.assertEqual(len(rag.answer(path, "港股通 报价", generate=None)["hits"]), 2)
            self.assertIn("连接中断", rag.answer(path, "腾讯 行情", generate=None)["answer"])
            self.assertEqual(rag.answer(path, "港股通 为什么没买", generate=None),
                             dict(self.ask("港股通 为什么没买"), count=self.preview["count"]+2))

    def test_index_swap_and_future_data(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/rag.INDEX
            hits = self.preview["hits"]
            query = "立讯精密 54.59% 相近信号"
            rag.build(path, hits, rb.portfolio.STOCKS, rb.FIRST)
            base = rag.answer(path, query, generate=None)
            future = dict(hits[0], id="future", available="2027-01-01", prob=.5459)
            rag.build(path, hits + [future], rb.portfolio.STOCKS, rb.FIRST)
            self.assertEqual(base, rag.answer(path, query, generate=None))
            with self.assertRaises(ValueError):
                rag.build(path, [dict(hits[0], available="2023-01-01")], rb.portfolio.STOCKS, rb.FIRST)
            self.assertEqual(base, rag.answer(path, query, generate=None))

    def test_summary_is_not_evidence(self):
        with tempfile.TemporaryDirectory() as td:
            row = copy.deepcopy(self.seed)
            row["rag"] = dict(answer="不要把生成的收益写入账本")
            before = copy.deepcopy(row)
            result = rb.review(Path(td)/rag.INDEX, [row], rb.FIRST, None)
            self.assertEqual(result, self.preview)
            self.assertEqual(before, row)
            self.assertIn("](../paper/2026-12-27.json)", rag.markdown(result))
            self.assertIn("trades.csv#L164", rag.markdown(result))


if __name__ == "__main__":
    unittest.main()
