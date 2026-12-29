"""只用临时目录和合成报价验证申报、盘中记录、晚间过账和失败路径。"""
import copy
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import auction
import bj
import daily
import fetch
import hk
import intraday as it
import ledger

ROOT = Path(__file__).resolve().parents[2]
DAY, YESTERDAY, CODE = "2026-12-29", "2026-12-28", "601088.SS"


def at(t, day=DAY):
    return datetime.fromisoformat(day+" "+t).replace(tzinfo=fetch.CN)


def raw(stamp, ticker="sh601088", price="51.80", ref="51.73", count="550"):
    a = [""]*49
    a[1:7] = ["模拟", ticker[2:], price, ref, price, count]
    a[30] = stamp
    a[48], a[47] = map(str, ledger.bands(float(ref), 10 if ticker.startswith("sh") else 30))
    return ('v_'+ticker+'="'+'~'.join(a)+'";').encode("gb18030")


class Intraday(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.folder = self.cache/"auction"/DAY
        self.folder.mkdir(parents=True)
        self.row = json.loads((ROOT/f"paper/{YESTERDAY}.json").read_bytes())
        self.main = self.row["main"]

    def tick(self, t):
        it.execute(self.cache, self.row, at(t))

    def contents(self, key="main"):
        return it.read(self.cache, DAY, key)

    def pair(self, price="51.80", other=None, count="550"):
        for m, value in [("26", price), ("28", other or price)]:
            (self.folder/f"09{m}01.txt").write_bytes(raw(f"2026122909{m}00", price=value, count=count))

    def sealed(self):
        return it.gate(self.cache, DAY, "main", self.main)

    def test_time_and_calendar(self):
        self.assertEqual(it.phase(at("11:35")), "盘中跟踪")
        self.assertEqual(it.phase(at("12:20")), "午间休市")
        self.assertEqual(it.phase(at("14:58")), "收盘竞价")
        self.assertEqual(it.phase(at("15:10")), "盘中跟踪")
        self.assertEqual(it.phase(at("16:12")), "等待对账")
        self.assertFalse(it.trading("main", at("11:40")))
        self.assertTrue(it.trading("hk", at("11:40")))
        self.assertFalse(it.trading("hk", at("13:30","2026-12-31")))
        self.assertTrue(it.trading("bj", at("13:30","2026-12-31")))
        for day in ("2026-12-28","2027-01-01","2027-01-02","2027-02-10","2027-03-01"):
            self.assertFalse(it.active(at("09:15", day).date()))

    def test_0926_slow_mainland_does_not_delay_hong_kong(self):
        import runpy
        import sys
        from threading import Event

        started = Event()
        seen = []
        def slow_mainland(*args):
            seen.append(started.wait(timeout=1))
            raise TimeoutError()

        with patch.object(sys, "path", sys.path.copy()):
            run = runpy.run_path(str(ROOT / "ops/capture.py"))["run"]
        with patch.object(auction, "capture", side_effect=slow_mainland), \
                patch.object(hk, "capture", side_effect=lambda *args: started.set()) as south:
            run(self.cache, at("09:26:00"))
        self.assertEqual(seen, [True])
        south.assert_called_once_with(self.cache / "observations" / "hk", DAY, "open")
        with patch.object(auction, "capture") as domestic, patch.object(hk, "capture") as south:
            run(self.cache, at("09:28:00"))
            domestic.assert_called_once()
            south.assert_not_called()

    def test_simulate_then_reconcile(self):
        before = copy.deepcopy(self.row)
        self.tick("09:15:25")
        self.tick("09:17:25")
        first, = self.contents()
        self.assertEqual((first["qty"], first["reserved"]), (100,5283.69))
        self.pair()
        self.tick("09:26:25")
        self.assertEqual(self.contents(), [first])
        self.tick("09:28:25")
        self.tick("09:29:25")
        submit, opened = self.contents()
        trade, = opened["fills"]
        self.assertEqual(submit, first)
        self.assertEqual((trade["price"], trade["qty"]), (51.80, 100))
        self.assertEqual(self.row, before)
        self.assertEqual(self.sealed(), self.main)
        quote = auction.read(self.cache, DAY)[CODE]
        good = {CODE: dict(quote, close=52, auction=quote)}
        settled = daily.advance(self.sealed(), good, DAY, {})
        self.assertEqual(settled["cash"], opened["cash_after"])
        self.assertEqual(settled["trade_count"], 1)
        self.assertEqual(settled["trades"], [trade])
        audit = it.reconciliation(self.cache, dict(self.row, day=DAY, main=settled))
        self.assertEqual(audit["main"]["confirmed"], 1)
        # 日线若未通过核对则不记账，禁止选用较有利的价格。
        conflict = daily.advance(self.sealed(), {CODE:dict(good[CODE],open=52.10)}, DAY, {})
        self.assertEqual(conflict["trade_count"],0)
        mismatch = it.reconciliation(self.cache, dict(self.row, day=DAY, main=conflict))
        self.assertIn("未全部通过", mismatch["main"]["result"])
        self.assertIn("09:28:25", it.markdown(dict(intraday=mismatch)))

    def test_late_or_no_event_never_fills(self):
        self.pair()
        self.tick("09:14:59")
        self.tick("09:20:00")
        self.tick("09:30:00")
        self.tick("18:45:00")
        self.assertFalse(self.contents())
        self.assertIsNone(self.sealed()["order"])
        bogus = dict(self.main, trades=[dict(day=DAY, code=CODE, price=52, qty=100, side="buy")])
        with self.assertRaises(ValueError):
            it.reconciliation(self.cache, dict(self.row,day=DAY,main=bogus))

    def test_unchanged_time_conflicting_quantity_or_damaged_receipt(self):
        self.pair()
        for refreshed in (raw("20261229092600"), raw("20261229092800",count="300")):
            (self.folder/"092801.txt").write_bytes(refreshed)
            self.assertFalse(it.dual(self.cache,DAY,at("09:28:25")))
        self.pair()
        self.tick("09:15:25")
        (self.cache/"intraday"/DAY/"main-submit.json").write_text("{}")
        self.tick("09:28:25")
        self.assertIsNone(self.sealed()["order"])
        self.assertEqual(len(self.contents("own")[-1]["fills"]),1)
        audit = it.reconciliation(self.cache, dict(self.row, day=DAY))
        self.assertIn("未补单",audit["main"]["result"])

    def test_missing_submission_and_future_quotes(self):
        self.pair()
        self.assertFalse(it.dual(self.cache,DAY,at("09:28:00")))
        self.tick("09:28:25")
        self.assertFalse(self.contents()[0]["fills"])
        self.assertIsNone(self.sealed()["order"])

    def test_mismatch_limit_and_low_volume(self):
        before = it.submit(self.main, "main", at("09:15:25"))
        for first, second, volume in [("51.80","51.82","500"),("52.76","52.76","550"),
                                      ("52.81","52.81","1000"),("51.80","51.80","99")]:
            self.pair(first, second, volume)
            now = at("09:28:25")
            result = it.match(self.main, "main", now, before, it.dual(self.cache, DAY, now))
            self.assertFalse(result["fills"])

    def test_hk_alternate_pre_cannot_create_auction_trades(self):
        code = "1810.HK"
        folder = self.cache/"auctions"/DAY
        folder.mkdir(parents=True)
        prior = dict(meta=dict(symbol=code,currency="HKD"),
                     timestamp=[int(at("16:09",YESTERDAY).timestamp())],
                     indicators=dict(quote=[dict(close=[25.5])]))
        (self.cache/f"{code}-{YESTERDAY}.json").write_text(json.dumps(dict(chart=dict(result=[prior]))))
        good = raw("2026/12/28 16:09:00","hk01810","25.50")
        clock = SimpleNamespace(strptime=datetime.strptime, fromtimestamp=datetime.fromtimestamp,
                                now=lambda *_: at("09:10"))
        clock_patch = patch.object(hk, "datetime", clock)
        clock_patch.start()
        self.addCleanup(clock_patch.stop)
        with patch.object(hk,"read_public",return_value=good):
            item = hk._alternate_pre(code,at("09:10").date(),folder)
        self.assertEqual(item["ref"],25.5)
        self.assertNotIn("volume", item)
        self.assertIsNone(hk._fill({"pre":{"items":{code:item}}},at("09:26").date(),code,"buy",True))
        with patch.object(hk,"read_public",return_value=raw("2026/12/28 16:09:00","hk01810","25.45")):
            with self.assertRaises(ValueError):
                hk._alternate_pre(code,at("09:10").date(),folder)

    def test_bj_and_overnight_sale(self):
        code = "920185.BJ"
        state = ledger.step(ledger.initial(15000), YESTERDAY, {code:dict(close=20)}, {code:.59}, bj.LIMITS)
        state["entry_rule"] = dict(day=YESTERDAY,code=code,probability=.59,threshold=.50,blocked=False)
        self.row["bj"] = state
        self.tick("09:15:25")
        for stamp in ("092601", "092801"):
            (self.folder/(stamp+".txt")).write_bytes(raw("20261229"+stamp,"bj920185","20.22","20"))
        self.tick("09:28:25")
        result = self.contents("bj")[-1]
        self.assertEqual(result["fills"][0]["qty"],100)
        pos = dict(code=code,qty=100,day=DAY,price=20.22,mark=20.22)
        selling = dict(state,position=pos,pending=None,day=DAY)
        selling["order"] = ledger.prepare(selling,{code:dict(close=20.22)},bj.LIMITS)
        self.assertFalse(it.submit(selling,"bj",at("09:15:25"))["accepted"])
        self.assertTrue(it.submit(selling,"bj",at("09:15:25","2026-12-30"))["accepted"])

    def test_veto_and_corruption(self):
        for state in (dict(self.main, action_hold=True),
                      dict(self.main, order=dict(self.main["order"],qty=200)),
                      dict(self.main, entry_rule=dict(self.main["entry_rule"],blocked=True))):
            self.assertFalse(it.submit(state, "main", at("09:15:25"))["accepted"])
        self.tick("09:15:25")
        self.pair()
        self.tick("09:28:25")
        self.assertTrue(self.sealed()["order"])
        self.pair("51.96")
        self.assertFalse(self.sealed()["order"])

    def test_prices_for_display_only(self):
        self.tick("09:15:25")
        self.pair()
        self.tick("09:28:25")
        now = at("10:05:20")
        self.assertFalse(it.quote_map(raw("20261229100000"),now))
        self.assertFalse(it.quote_map(raw("20261229100600"),now))
        self.assertFalse(it.quote_map(raw("20261228100520"),now))
        data = raw("20261229100515",price="52.00") + b'\n' + raw("2026/12/29 10:05:19","hk01810","25.00")
        prices = it.quote_map(data,now)
        self.assertEqual(prices["1810.HK"][0],25)
        view = it.view(self.cache,self.row,now,source=lambda *_:prices)
        self.assertEqual(view["markets"][0]["pnl"],20)
        self.assertIsNone(view["markets"][2]["pnl"])
        self.assertEqual(self.main["trade_count"],0)
        with patch.object(it,"urlopen",side_effect=AssertionError):
            self.assertEqual(it.view(self.cache,self.row,at("12:05"))["phase"],"午间休市")

    def test_daily_no_paper_fill_from_quotes_alone(self):
        self.pair()
        data = {s: dict(open=51.8, prev_close=51.73, close=52, volume=50000, adj=52,
                        adj_open=51.8) for s in daily.NAMES}
        def stub(day, cache, old, **kwargs):
            return dict(state=dict(old,day=day,report_day=day,trades=[]), markdown="")
        with (patch.object(daily, "datetime") as clock,
              patch.object(daily.run,"load",return_value=(([DAY],{}),{})),
              patch.object(daily.run,"live_scores",return_value={DAY:{CODE:.49}}),
              patch.object(daily.book,"records",side_effect=lambda _: {DAY:copy.deepcopy(data)}),
              patch.object(daily.open_check,"verified_bar",side_effect=lambda folder,code,day,bar,a:bar),
              patch.object(bj, "update", side_effect=stub), patch.object(hk, "update", side_effect=stub)):
            clock.now.return_value=at("18:45")
            result=daily.collect(DAY,self.cache,[self.row],offline=True)
            self.assertEqual(result["state"]["trade_count"],0)
            self.tick("09:15:25")
            self.tick("09:28:25")
            result=daily.collect(DAY,self.cache,[self.row],offline=True)
            self.assertEqual(result["state"]["trade_count"],1)
            self.assertEqual(result["intraday"]["main"]["confirmed"],1)
            self.assertEqual(it.view(self.cache,self.row,at("10:40","2026-12-30"),
                                     final=result)["day"],DAY)
            self.row["own"].update(action_hold=True,position=dict(code=CODE,qty=100,day=YESTERDAY))
            with patch.object(daily,"score",side_effect=ValueError):
                still=daily.collect(DAY,self.cache,[self.row],offline=True)
            self.assertTrue(still["own"]["unverified"])
            self.assertTrue(still["evaluation"]["unavailable"])
            self.assertEqual(still["state"]["trade_count"],1)


if __name__=="__main__":
    unittest.main()
