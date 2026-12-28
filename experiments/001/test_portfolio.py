"""Synthetic round trips never enter the live account."""
import csv
from copy import deepcopy
from datetime import date
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import bj
import daily
import hk
import ledger
import portfolio


class PortfolioTests(unittest.TestCase):
    def setUp(self):
        exp = Path(__file__).resolve().parent
        self.start = json.loads((exp.parents[1]/"paper/2026-12-27.json").read_bytes())
        self.first = json.loads((exp/"first_orders.json").read_bytes())["main"]
        self.code = self.first["code"]

    def row(self, old, day, **changes):
        row = dict(old, day=day, **changes)
        row["state"] = daily.account(day, row["main"], row["bj"], hk._prior(row["hk"]), [old])
        return row

    def fill(self):
        old = dict(self.start["main"], order=self.first)
        quote = dict(day=daily.START, prev_close=47.06, open=47.61, volume=10000, upper=51.77, lower=42.35)
        bar = dict(open=47.61, close=47.68, volume=50000, prev_close=47.06, auction=quote)
        # Deliberately change the current close signal, so it cannot explain the morning buy.
        state = daily.advance(old, {self.code:bar}, daily.START, {self.code:.25})
        return self.row(self.start, daily.START, main=state, signals={self.code:.25}, own=deepcopy(state))

    def test_preopen_is_an_intention(self):
        original = deepcopy(self.start)
        p, rows = portfolio.build(self.start, [], opening=True)
        self.assertEqual([m["weight"] for m in p["markets"]], [.50,.15,.35])
        self.assertEqual((p["available"],p["held"],p["trade_count"],rows), (100000,0,0,[]))
        self.assertIn("9,609.90",p["markets"][0]["plan"])
        self.assertIn("54.59%",p["markets"][0]["reason"])
        self.assertIn("48.00%",p["markets"][1]["reason"])
        self.assertIn("40.34%",p["markets"][2]["reason"])
        self.assertEqual(original, self.start)
        with self.assertRaises(ValueError):
            portfolio.build(self.fill(), [], opening=True)

    def test_signal_day_fee_basis_and_shadow_exclusion(self):
        row = self.fill()
        p, log = portfolio.build(row,[self.start])
        t, = log
        self.assertEqual(t["probability"], self.start["signals"][self.code])
        self.assertEqual(t["signal_day"], "2026-12-25")
        self.assertNotIn("25.00%",t["reason"])
        self.assertEqual(p["held"],9536)
        self.assertEqual(p["unrealized"],round(p["held"]-t["basis"],2))
        self.assertEqual(p["unrealized"], p["day_pnl"])
        self.assertEqual(p["realized"], 0)
        self.assertEqual(p["fees"], t["fees"])
        self.assertEqual(p["trade_count"], 1)
        self.assertIsNone(t["pnl"])
        self.assertEqual(t["weight"],t["basis"]/100000)
        self.assertIn("立讯精密",p["markets"][0]["position"])
        self.assertEqual(list(csv.DictReader(StringIO(portfolio.trade_csv(log))))[0]["股票"], "立讯精密")

    def test_net_exit_and_repeated_market_state(self):
        first = self.fill()
        d = "2026-12-29"
        low, high = ledger.bands(47.68,10)
        quote = dict(day=d,prev_close=47.68,open=48,volume=10000,upper=high,lower=low)
        bar = dict(open=48,close=49,volume=60000,prev_close=47.68,auction=quote)
        sold = daily.advance(first["main"],{self.code:bar},d,{})
        second = self.row(first, d, main=sold, signals={})
        snap, log = portfolio.build(second, [self.start,first])
        buy, sale = log
        self.assertEqual(sale["pnl"],round(buy["cash_flow"] + sale["cash_flow"],2))
        self.assertEqual(sale["pnl"], snap["realized"])
        self.assertEqual(snap["realized"], snap["net_pnl"])
        self.assertEqual(snap["unrealized"], 0)
        self.assertIn("未超过",sale["reason"])
        self.assertIn("配对净盈亏",portfolio.markdown(snap,"a.svg"))
        weekend = self.row(second,"2027-01-02",weekly=True)
        p, history = portfolio.build(weekend,[self.start,first,second])
        self.assertFalse(p["trades"])
        self.assertEqual(p["trade_count"],2)
        self.assertEqual(p["day_pnl"],0)
        self.assertEqual(log, history)
        self.assertIn("休市",p["markets"][0]["reason"])

    def test_north_signal_and_held_cash(self):
        sym = next(iter(bj.NAMES))
        prev = ledger.step(ledger.initial(15000),"2026-12-25",{sym:dict(close=10)}, {sym:.61}, bj.LIMITS)
        prev["probabilities"] = {sym:.61}
        first = dict(self.start, bj=prev)
        q = dict(day=daily.START,prev_close=10,open=10,volume=800,lower=7,upper=13)
        bar = dict(open=10,close=9.5,volume=2000,prev_close=10,auction=q)
        now = ledger.step(prev, daily.START,{sym:bar},{},bj.LIMITS)
        p, log = portfolio.build(self.row(first,daily.START,bj=now),[first])
        self.assertIn("61.00%", log[0]["reason"])
        self.assertEqual(log[0]["market"],"北交所")
        self.assertLess(p["markets"][1]["unrealized"],0)
        self.assertEqual(p["held"],now["position"]["qty"]*9.5)

    def test_hk_receivables_and_recognition(self):
        code = "1810.HK"
        prev = dict(hk.initial(),day="2026-12-24",target=code,next=daily.START,scores={code:.60})
        first = dict(self.start,hk=prev)
        for exit_price in (26,23):
            s = hk.initial()
            s.update(report_day=daily.START,day=daily.START)
            hk._book(s,hk.FIRST,code,"buy",25,.86,"open")
            s["position"]["mark"] = 4400.
            s.update(available=s["cash"], equity=round(s["cash"]+4400,2))
            held, _ = portfolio.build(self.row(first,daily.START,hk=s), [first])
            self.assertEqual(held["held"],4400)
            self.assertEqual(held["unrealized"], round(4400-s["position"]["basis"],2))
            hk._book(s,hk.FIRST,code,"sell",exit_price,.85,"close")
            s["equity"] = round(s["cash"]+s["unsettled"][-1]["recognized"],2)
            today = self.row(first,daily.START,hk=s)
            p, log = portfolio.build(today,[first])
            self.assertEqual(log[0]["signal_day"], "2026-12-24")
            self.assertIn("日内策略", log[1]["reason"])
            self.assertEqual(p["realized"], min(log[1]["pnl"],0))
            self.assertEqual(p["deferred"], max(log[1]["pnl"],0))
            self.assertEqual(p["equity"],round(p["available"] + p["pending_value"],2))
            matured = hk.simulate(s,date(2026,12,30),{},{},{},{})
            p, _ = portfolio.build(self.row(today,"2026-12-30",hk=matured),[first,today])
            self.assertEqual((p["pending_value"],p["deferred"],p["realized"]),(0,0,log[1]["pnl"]))
            self.assertEqual(p["day_pnl"],max(log[1]["pnl"],0))

    def test_inconsistent_data_cannot_generate_valid_report(self):
        for prop in ("total_fees", "trade_count", "equity"):
            row=self.fill()
            row["state"][prop]+=1
            with self.assertRaises(ValueError):
                portfolio.build(row,[self.start])

    def test_weekly_links_and_snapshot(self):
        row=self.fill()
        row.update(weekly=True,monday=daily.START)
        with TemporaryDirectory() as t:
            output=Path(t)
            live=daily.render(row,[self.start],output)
            data=json.loads((output/"paper"/(daily.START+".json")).read_bytes())
            self.assertEqual(live["portfolio"],data["portfolio"])
            week, = (output/"reports/weekly").glob("*.md")
            for path in ("../2026-12-28-allocation.svg","../../paper/trades/2026-12-28.csv"):
                self.assertIn("]("+path+")",week.read_text())
                self.assertTrue((week.parent/path).is_file())

    def test_input_change_is_a_diagnostic(self):
        model = dict(inputs=[self.code], mean=[0]*3, scale=[1]*3, weights=[0,0,0,1])
        closes = np.ones((4,9))
        closes[-1,:] = 1.1
        p = round(float(1/(1+np.exp(-.1))),12)
        scores = {self.code:p}
        test = portfolio.sensitivity("2026-12-25",scores,closes,{self.code:model})
        self.assertEqual(test["alternatives"][self.code],.5)
        self.assertEqual(scores[self.code],p)
        with self.assertRaises(ValueError):
            portfolio.sensitivity("2026-12-25",{self.code:.99},closes,{self.code:model})
