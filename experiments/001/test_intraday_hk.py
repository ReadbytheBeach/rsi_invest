"""离线南向盘中测试。模拟快照只在内存中使用。"""

from copy import deepcopy
from datetime import date, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import hk
from intraday_hk import evaluate, restrict


CODE = "1810.HK"


class IntradayHongKongTests(unittest.TestCase):
    def setUp(self):
        self.setup_day(hk.FIRST)

    def setup_day(self, d):
        self.day = d
        self.old = dict(hk.initial(), day=str(hk.session(d, -1)), next=str(d),
                        target=CODE, scores={CODE: .56})
        self.old["entry_rule"] = dict(code=CODE, day=self.old["day"], probability=.56,
                                      threshold=.50, blocked=False)
        self.cn = dict(day=str(d), trading_day=True, eligible=["01810"], eligible_sell=["01810"],
                       closed="下午" if d == hk.HALF else "正常", quota=1_000_000,
                       quota_time=f"{d} 09:09:55", captured=f"{d}T09:10:03+08:00",
                       ref_sell=.88, ref_buy=.83)
        hour = "12" if d == hk.HALF else "16"
        self.times = dict(pre="09:10:10", open="09:26:20", preclose=hour+":02:10", close=hour+":15:10")
        self.items = dict(pre=dict(ref=25, buy=25.24, sell=24.76),
                          open=dict(at="09:21:55", price=25., volume=200),
                          preclose=dict(ref=26, sell=25.74),
                          close=dict(at=hour+":08:45", price=26., volume=200))
        self.snap = {s: dict(day=str(d), stage=s, time=t, items={CODE: self.items[s]})
                     for s, t in self.times.items()}
        self.snap["pre"]["cn"] = self.cn

    def at(self, stage, prior, clock=None):
        now = datetime.fromisoformat(f"{self.day}T{clock or self.times[stage]}+08:00")
        return evaluate(self.old, now, self.snap, prior)

    def cycle(self):
        receipts = []
        for stage in hk.STAGES:
            receipts.append(self.at(stage, receipts))
        return receipts

    def settle(self, receipts, **overrides):
        data = dict(self.cn, settle_sell=.86, settle_buy=.85)
        data.update(overrides)
        audit = {CODE: {"yahoo": "ok"}}
        bars = {CODE: {self.day: (25, 26)}}
        return hk.simulate(self.old, self.day, bars, audit, restrict(self.snap, receipts), data)

    def carried(self):
        pos = dict(code=CODE, qty=200, day=self.old["day"], price=25, last_close=25,
                   mark=4200, basis=4300)
        self.old.update(position=pos, sources={CODE: {"yahoo": "ok"}}, unverified=True)

    def test_intraday_only_then_evening_settlement(self):
        initial = deepcopy((self.old, self.snap))
        receipts = self.cycle()
        pre, first, sell, last = receipts
        self.assertEqual([r["stage"] for r in receipts], list(hk.STAGES))
        self.assertEqual((pre["side"], pre["qty"], pre["limit"]), ("buy", 200, 25.24))
        gross = 25.24 * 200
        self.assertEqual(pre["reserved"], hk._round((gross + sum(hk.costs(gross).values()))*.88,
                                                     hk.ROUND_CEILING))
        self.assertEqual(sell["side"], "sell")
        self.assertFalse(pre["fills"] or sell["fills"])
        self.assertEqual([t["price"] for r in receipts for t in r["fills"]], [25, 26])
        self.assertEqual((first["fills"][0]["side"], last["fills"][0]["side"]), ("buy", "sell"))
        self.assertNotIn("pnl", json.dumps(receipts, allow_nan=False))
        self.assertFalse(self.settle(receipts, settle_buy=None)["trades"])
        final = self.settle(receipts)
        self.assertEqual([t["fx"] for t in final["trades"]], [.86, .85])
        self.assertLess(final["cash"], final["equity"])
        self.assertEqual((self.old, self.snap), initial)

    def test_must_have_prior_order_and_no_backfill(self):
        pre, first, sell, last = self.cycle()
        for receipts in ([], [first], [pre, sell, last], [pre, pre, first]):
            self.assertFalse(self.settle(receipts)["trades"])
        self.assertFalse(self.at("open", [])["fills"])
        self.assertFalse(self.at("open", [pre, first])["fills"])
        self.assertFalse(self.at("preclose", [pre])["side"])
        for receipts in ([pre, first], [pre, first, last], [pre, first, sell]):
            state = self.settle(receipts)
            self.assertEqual([t["side"] for t in state["trades"]], ["buy"])
            self.assertEqual(state["position"]["code"], CODE)

    def test_mismatch_or_tamper_rejected(self):
        receipts = self.cycle()
        for bad in (dict(price=24.98), dict(qty=400), dict(code="0700.HK"), dict(side="sell")):
            with patch.dict(receipts[1]["fills"][0], bad):
                self.assertFalse(self.settle(receipts)["trades"])
        for bad in (dict(day="2026-12-24"), dict(time="09:15:00"), dict(time="09:10:01"), dict(limit=25.26)):
            with patch.dict(receipts[0], bad):
                self.assertFalse(self.settle(receipts)["trades"])
        self.items["open"]["price"] = 24.98
        self.assertFalse(self.settle(receipts)["trades"])

    def test_preopen_rejects_stale_quota_ineligible_unfunded_or_blocked(self):
        for bad in (dict(quota=0), dict(quota=500), dict(eligible=[]), dict(trading_day=False),
                    dict(closed="下午"), dict(ref_sell=None), dict(ref_buy=0),
                    dict(quota_time=f"{self.day} 09:01:00"), dict(quota_time=f"{self.day} 09:10:11"),
                    dict(captured=f"{self.day}T09:16:00+08:00")):
            with self.subTest(bad=bad), patch.dict(self.cn, bad):
                self.assertFalse(self.at("pre", [])["side"])
        rule = dict(day=self.old["day"], code=CODE, threshold=.52, probability=.52, blocked=False)
        for bad in (dict(available=4200), dict(cash=4000), dict(currency="HKD"), dict(next=None),
                    dict(target=None), dict(scores={CODE: .52}, entry_rule=rule),
                    dict(entry_rule=dict(rule, blocked=True, probability=.56))):
            with self.subTest(bad=bad), patch.dict(self.old, bad):
                self.assertFalse(self.at("pre", [])["side"])
        self.items["pre"]["buy"] = 25.26
        self.assertFalse(self.at("pre", [])["side"])

    def test_real_auction_windows_and_same_price_queue(self):
        for bad in (dict(at="09:22:01"), dict(at="09:20:71"), dict(volume=199),
                    dict(price=25.24), dict(price=25.01)):
            with patch.dict(self.items["open"], bad):
                self.assertFalse(any(r["fills"] for r in self.cycle()))
        self.assertFalse(self.at("pre", [], "09:10:01")["side"])
        self.assertFalse(self.at("pre", [], "09:15:00")["side"])
        del self.snap["preclose"]
        self.assertEqual(len(self.settle(self.cycle())["trades"]), 1)

    def test_disconnect_is_not_a_price_or_volume_rejection(self):
        pre = self.at("pre", [])
        packet = self.snap["open"]
        packet.update(items={}, errors=[CODE+" RemoteDisconnected"], attempts={CODE: 2})
        receipt = self.at("open", [pre])
        self.assertIn("连接中断", receipt["reason"])
        self.assertEqual((receipt["status"], receipt["fills"], receipt["reserved"]), ("未成交", [], 0))
        self.assertFalse(self.settle([pre, receipt])["trades"])
        packet["errors"] = ["0700.HK RemoteDisconnected", CODE+" ValueError"]
        self.assertNotIn("连接中断", self.at("open", [pre])["reason"])
        packet["items"][CODE] = dict(self.items["open"], price=pre["limit"])
        self.assertIn("限价", self.at("open", [pre])["reason"])

    def test_legacy_disconnect_explained_only_with_matching_snapshot(self):
        import intraday

        self.setup_day(date(2026, 12, 29))
        day = str(self.day)
        now = datetime.fromisoformat(day + "T09:35:00+08:00")
        packet = self.snap["open"]
        packet.update(items={}, errors=[CODE+" RemoteDisconnected"])
        pre = self.at("pre", [])
        receipt = self.at("open", [pre])
        self.assertEqual(receipt["reason"], "缺有效竞价分笔或时间不符")
        with TemporaryDirectory() as tmp:
            cache = Path(tmp)
            for r in (pre, receipt):
                intraday.record_once(cache, "hk", r)
            path = cache / "observations" / "hk" / "auctions" / day / "open.json"
            path.parent.mkdir(parents=True)
            def displayed():
                view = intraday.view(cache, None, now, source=lambda *_: {})
                return next(m["reason"] for m in view["markets"] if m["code"] == CODE)

            self.assertEqual(displayed(), receipt["reason"])
            path.write_text(json.dumps(packet))
            self.assertIn("连接中断", displayed())
            path.write_text(json.dumps(dict(packet, time="09:25:59")))
            self.assertEqual(displayed(), receipt["reason"])
            self.assertEqual(intraday.read(cache, day, "hk"), [pre, receipt])

    def test_unsealed_signals_and_missing_evidence(self):
        self.setup_day(date(2026, 12, 29))
        del self.old["entry_rule"]
        self.assertFalse(self.at("pre", [])["side"])
        self.old.update(target=None, scores={CODE: .40338376})
        self.assertIn("40.34%", self.at("pre", [])["reason"])
        self.assertFalse(restrict({"pre": {"items": None}}, []))
        self.assertFalse(restrict({}, []))

    def test_only_prior_evidence_can_affect_a_decision(self):
        receipts = self.cycle()
        self.snap = {"pre": self.snap["pre"]}
        self.assertEqual(receipts[0], self.at("pre", []))
        self.assertFalse(self.at("open", [receipts[0]])["fills"])
        self.carried()
        self.old["sources"][CODE].update(actions={str(self.day): ["splits"]})
        self.assertFalse(self.at("pre", [])["side"])

    def test_clock_to_evening_ledger(self):
        import intraday

        self.setup_day(date(2026, 12, 29))
        day = str(self.day)
        prior = dict(day=self.old["day"], hk=self.old)
        end = dict(self.cn, settle_sell=.86, settle_buy=.85)
        with TemporaryDirectory() as tmp, patch.object(hk, "datetime") as clock, \
                patch.object(hk, "history", return_value=({}, {})), \
                patch.object(hk, "_load_cn", return_value=end):
            cache = Path(tmp)
            where = cache / "observations" / "hk"
            folder = where / "auctions" / day
            folder.mkdir(parents=True)
            clock.now.return_value = datetime.fromisoformat(day + "T19:00:00+08:00")
            for stage, snap in self.snap.items():
                (folder / (stage + ".json")).write_text(json.dumps(snap))
            # 即使四份报价齐全，没封存盘中回执也不能在晚间补交易。
            self.assertFalse(hk.update(day, where, self.old)["state"]["trades"])
            for when in self.times.values():
                now = datetime.fromisoformat(f"{day}T{when}+08:00")
                intraday.execute(cache, prior, now)
                intraday.execute(cache, prior, now)
            self.assertEqual(len(intraday.read(cache, day, "hk")), 4)
            final = hk.update(day, where, self.old)["state"]
            self.assertEqual([t["side"] for t in final["trades"]], ["buy", "sell"])

    def test_existing_holding_is_sold_once_or_kept_for_review(self):
        self.carried()
        self.cn.update(eligible=[], quota=0)
        receipts = self.cycle()
        self.assertEqual(receipts[0]["side"], "sell")
        self.assertEqual([t["side"] for r in receipts for t in r["fills"]], ["sell"])
        self.assertEqual(len(self.settle(receipts)["trades"]), 1)
        self.items["open"]["price"] = 24.76
        late = self.cycle()
        self.assertEqual([t["auction"] for r in late for t in r["fills"]], ["close"])
        self.assertEqual(self.settle(late)["trades"][0]["auction"], "close")
        for bad in (dict(review="停牌待核"), dict(last_close=26), dict(qty=100), dict(price=15)):
            with patch.dict(self.old["position"], bad):
                self.assertFalse(any(r["side"] for r in self.cycle()))
        self.cn["eligible_sell"] = []
        self.assertFalse(any(r["side"] for r in self.cycle()))
        self.assertEqual(restrict(self.snap, [])["pre"]["items"][CODE], {"ref": 25})

    def test_half_day_holiday_and_last_entry(self):
        self.setup_day(hk.HALF)
        self.assertEqual(len(self.settle(self.cycle())["trades"]), 2)
        self.assertFalse(self.at("preclose", [], "16:02:10")["side"])
        for d in (date(2027, 2, 10), date(2027, 2, 25), date(2027, 2, 27)):
            self.setup_day(d)
            self.assertFalse(any(r["side"] for r in self.cycle()))
        self.setup_day(hk.LAST)
        self.carried()
        self.assertEqual(self.at("pre", [])["side"], "sell")

    def feedback(self, packet, receipts):
        from intraday_hk import opening_feedback
        rows = opening_feedback(self.day, packet, receipts)
        self.assertCountEqual([r["code"] for r in rows], hk.NAMES)
        return {r["code"]: r for r in rows}

    def test_feedback_without_orders_still_checks_both_stocks(self):
        self.old.update(target=None, scores={CODE: .43})
        packet = self.snap["open"]
        packet["attempts"] = {"0700.HK": 1, CODE: 2}
        packet["items"]["0700.HK"] = dict(at="09:20:00", price=359., volume=1)
        rows = self.feedback(packet, self.cycle())
        for code, retries in (("0700.HK", 0), (CODE, 1)):
            item = rows[code]
            self.assertEqual((item["connection"], item["retries"], item["status"]),
                             ("已返回", retries, "无委托"))
            self.assertIs(item["verified"], True)

    def test_feedback_legacy_disconnect_has_no_retry_count(self):
        packet = self.snap["open"]
        packet.update(items={}, errors=[CODE + " RemoteDisconnected"])
        receipts = self.cycle()
        before = deepcopy((packet, receipts))
        item = self.feedback(packet, receipts)[CODE]
        self.assertEqual((item["connection"], item["retries"], item["status"]),
                         ("连接中断", None, "未成交"))
        self.assertIs(item["verified"], False)
        self.assertEqual((packet, receipts), before)

    def test_feedback_invalid_print_or_missing_snapshot(self):
        prior = [self.at("pre", [])]
        for bad in (dict(at="09:19:59"), dict(at="09:22:01"), dict(price=25.01),
                    dict(volume=0), dict(volume=1.5), dict(volume=True)):
            with self.subTest(bad=bad), patch.dict(self.items["open"], bad):
                item = self.feedback(self.snap["open"], prior)[CODE]
                self.assertIs(item["verified"], False)
                self.assertEqual(item["status"], "缺回执")
        for item in self.feedback({}, prior).values():
            self.assertEqual((item["connection"], item["retries"], item["status"]),
                             ("未记录", None, "缺回执"))
            self.assertIs(item["verified"], False)

    def test_feedback_in_report_preserves_failed_check_and_filters_errors(self):
        import intraday

        self.setup_day(date(2026, 12, 30))
        day = str(self.day)
        packet = self.snap["open"]
        packet.update(items={}, errors=[CODE+" ValueError", "0700.HK RemoteDisconnected", "private message"],
                      attempts={CODE: 1, "0700.HK": 2},
                      received={CODE: ["quote", "ticks"], "0700.HK": ["quote"]})
        with TemporaryDirectory() as tmp:
            cache = Path(tmp)
            where = cache / "observations" / "hk" / "auctions" / day
            where.mkdir(parents=True)
            (where / "open.json").write_text(json.dumps(packet))
            for r in self.cycle()[:2]:
                intraday.record_once(cache, "hk", r)
            row = dict.fromkeys(intraday.portfolio.MARKETS, {"trades": []})
            audit = intraday.reconciliation(cache, dict(row, day=day))
            report = intraday.markdown(dict(intraday=audit))
            self.assertIn("小米集团 | 已返回 | 已返回 | 0 | 未通过 | 未成交", report)
            self.assertIn("腾讯控股 | 已返回 | 连接中断 | 1 | 未通过 | 无委托", report)
            self.assertNotIn("private message", report)
            self.assertNotIn("RemoteDisconnected", report)
            self.assertNotIn("ValueError", report)
            self.assertEqual(audit["hk"]["confirmed"], 0)

    def test_feedback_matching_evidence_is_required_for_a_fill(self):
        import intraday

        self.setup_day(date(2026, 12, 30))
        day = str(self.day)
        packet = self.snap["open"]
        packet.update(attempts={CODE: 2}, received={CODE: ["quote", "ticks"]})
        now = datetime.fromisoformat(day + "T09:30:25+08:00")
        with TemporaryDirectory() as tmp:
            cache = Path(tmp)
            path = cache / "observations" / "hk" / "auctions" / day / "open.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(packet))
            for receipt in self.cycle()[:2]:
                intraday.record_once(cache, "hk", receipt)

            def feedback():
                view = intraday.view(cache, None, now, source=lambda *_: {})
                rows = next(m["opening"] for m in view["markets"] if m["code"] == CODE)
                return next(r for r in rows if r["code"] == CODE)

            item = feedback()
            self.assertEqual((item["retries"], item["verified"], item["status"]),
                             (1, True, "模拟成交待复核"))
            path.write_text(json.dumps(dict(packet, time="09:25:00")))
            self.assertEqual(feedback()["status"], "证据不符")
            self.assertFalse(feedback()["verified"])


if __name__ == "__main__":
    unittest.main()
