import unittest
from datetime import date, timedelta
from unittest.mock import patch
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

import bj
import daily
import hk
import ledger


class Trial(unittest.TestCase):
    def test_total(self):
        full = daily.account(daily.ZERO, ledger.initial(50000), ledger.initial(15000),
                             hk.initial(), [])
        self.assertEqual((full["equity"], full["total_return"]), (100000, 0))
        self.assertEqual(full["available"], 100000)
        port = dict(hk.initial(), equity=34990, cash=15000, available=15000, fees=10.0,
                    unsettled=[dict(recognized=19990)], trade_count=2)
        s = daily.account(daily.START, ledger.initial(50000), ledger.initial(15000), port, [])
        self.assertEqual((s["equity"], s["total_fees"], s["available"], s["held_value"]),
                         (99990, 10, 80000, 0))
        with self.assertRaises(ValueError):
            daily.account(daily.ZERO, ledger.initial(50000), ledger.initial(15000),
                          dict(port, currency="HKD"), [])

    def test_trial_no_weekend_order_and_last_sell(self):
        code = "002475.SZ"
        bars = {code: dict(open=45, close=46, prev_close=46, volume=800,
                           auction=dict(day=daily.START, open=45, prev_close=46, volume=800,
                                        upper=50.60, lower=41.40))}
        signals = {code: 0.6}
        first = daily.advance(ledger.initial(50000), bars, "2026-12-25", signals)
        self.assertFalse(first["trades"])
        self.assertEqual(daily.advance(first, bars, "2026-12-25", signals), first)
        second = daily.advance(first, bars, "2026-12-28", signals)
        self.assertEqual(second["position"]["qty"], 200)
        self.assertEqual(second["trades"][0]["signal_day"], "2026-12-25")
        self.assertLessEqual(50000 - second["cash"], 10000)
        bars[code]["auction"]["day"] = "2027-02-25"
        last = daily.advance(second, bars, "2027-02-25", signals)
        self.assertIsNone(last["pending"])
        bars[code]["auction"]["day"] = daily.EXIT
        closed = daily.advance(last, bars, daily.EXIT, signals)
        self.assertIsNone(closed["position"])
        self.assertEqual(closed["trades"][0]["side"], "sell")
        blocked = daily.advance(last, {}, daily.EXIT, signals)
        self.assertTrue(blocked["position"])
        self.assertFalse(blocked["trades"])

    def test_mature_forecasts_only(self):
        bars = {d: {"s": {"adj_open": 1+i}} for i,d in enumerate(["2026-12-25","2026-12-28","2026-12-29"])}
        r = dict(main=dict(day="2026-12-25"), signals={"s":.7}, own_signals={"s":.5})
        self.assertEqual(daily.score([r], bars, "2026-12-28")["n"], 0)
        value = daily.score([r,r,r], bars, "2026-12-29")
        self.assertEqual(value["n"], 1)
        self.assertAlmostEqual(value["brier"], .09)

    def test_period(self):
        self.assertEqual(daily.ready(date(2027,2,13)), "2027-02-04")
        self.assertEqual(daily.ready(date(2027,2,28)), daily.EXIT)
        with self.assertRaises(ValueError):
            daily.collect("2027-03-01", Path("."), [])

    def test_first_session_three_markets(self):
        seed = Path(__file__).resolve().parents[2] / "paper/2026-12-27.json"
        initial = json.loads(seed.read_text())
        d, sym = daily.START, "002475.SZ"
        data = {s:dict(prev_close=47.06, open=47.61, close=47.68,
                       adj=47.68, volume=5000) for s in daily.NAMES}
        quote = dict(day=d, prev_close=47.06, open=47.61, volume=5000, upper=51.77, lower=42.35)
        def market(day, cache, old, **kwargs):
            return dict(state=old, markdown="北交所")
        def port(day, cache, old):
            return dict(state=hk._prior(old), markdown="港股通")
        with (TemporaryDirectory() as t,
              patch.object(daily.run, "load", return_value=(([d], {}), {})),
              patch.object(daily.book, "records", return_value={d:data}),
              patch.object(daily.run, "live_scores", return_value={d:{sym:.55}}),
              patch.object(bj, "update", side_effect=market),
              patch.object(hk, "update", side_effect=port)):
            out = Path(t)
            for q in ({}, {sym:quote}):
                with patch.object(daily.auction, "read", return_value=q):
                    row = daily.collect(d, out, [initial], offline=True)
                    self.assertFalse(row["status"])
                    self.assertFalse(row["weekly"])
                    self.assertEqual(row["hk"]["currency"], "CNY")
                    self.assertEqual(row["state"]["trade_count"], int(bool(q)))
                    self.assertEqual(row["main"]["trade_count"], row["own"]["trade_count"])
                    self.assertEqual(row["state"]["equity"], row["main"]["equity"] + 50000)
                    if q:
                        trade, = row["main"]["trades"]
                        self.assertEqual((trade["qty"],trade["limit"]), (200,48))
                        self.assertEqual(trade["fees"], row["state"]["total_fees"])
                    live = daily.render(row, [initial], out)
                    self.assertEqual(live["goal"]["elapsed"], 1)
                    self.assertEqual((out/"reports/latest.md").read_bytes(),
                                     (out/f"reports/{d}.md").read_bytes())
            self.assertNotIn("order",initial["main"])

    def test_weekly_snapshot(self):
        seed = Path(__file__).resolve().parents[2] / "paper/2026-12-27.json"
        if not seed.exists():
            self.skipTest("Initial report unavailable")
        row = json.loads(seed.read_text())
        with TemporaryDirectory() as d:
            output = Path(d)
            daily.render(row, [], output)
            ET.parse(output / "reports/2026-12-27.svg")
            self.assertTrue((output / "reports/weekly/2026-W52.md").exists())
            with self.assertRaises(ValueError):
                daily.collect(daily.ZERO, output, [row])

    def test_three_trading_days_use_frozen_direction_not_future_or_previous_week(self):
        a, b, c = "601088.SS", "002475.SZ", "688981.SS"

        def sample(day, value):
            return dict(day=day, changes={a: -.01, b: .01, c: .02},
                        observations={a: {"ths_flow": value}, b: {"ths_flow": -1},
                                      c: {"ths_flow": 0, "net": 17}})

        now = sample("2027-01-04", 1)
        before = [sample(d, 1) for d in ("2026-12-29", "2026-12-30", "2026-12-31")]
        note = daily.flow_note(now, before)
        self.assertIn("当日可核验 3/9", note)
        self.assertIn("资料齐全 3 只） | 中国神华 | 立讯精密 |", note)
        self.assertIn("跌 中国神华 | 涨 立讯精密", note)
        self.assertIn("中芯国际", note)
        before[-1]["observations"][a]["ths_flow"] = None
        note = daily.flow_note(now, before + [sample("2027-01-05", 1)])
        self.assertIn("资料齐全 2 只） | — | 立讯精密 |", note)
        self.assertIn("资料齐全 0 只） | — | — |", daily.flow_note(now, before[:-1]))
        self.assertEqual(daily.flow_note(sample("2027-01-01", 1), before), "")

    def test_old_report_unchanged_and_missing_data_not_neutral(self):
        record = dict(day="2026-12-29", changes={}, observations={"601088.SS": {"net": 0}})
        self.assertEqual(daily.flow_note(record, []), "")
        record["observations"]["601088.SS"]["ths_flow"] = None
        note = daily.flow_note(record, [])
        self.assertIn("当日可核验 0/9", note)
        self.assertNotIn("净额为零", note)

    def test_no_broker_actions(self):
        state = ledger.initial(15000)
        with patch.object(bj, "update", side_effect=ValueError):
            result = daily.submarket(bj, "2026-12-28", Path("."), state, "北交所")
        self.assertEqual(result["state"], dict(state, unverified=True))

    def test_closures_and_stale_plan(self):
        code = "002475.SZ"
        state = daily.advance(ledger.initial(50000), {code:dict(close=46)}, "2026-12-25", {code:.6})
        for day in ("2026-12-26", "2027-01-01", "2027-02-05"):
            with self.assertRaises(ValueError):
                daily.advance(state, {}, day, {})
        bar = dict(open=45, close=46, prev_close=46, volume=800,
                   auction=dict(day="2026-12-29", open=45, prev_close=46, volume=800,
                                upper=50.60, lower=41.40))
        self.assertFalse(daily.advance(state, {code:bar}, "2026-12-29", {})["trades"])

    def test_hold_on_corporate_event(self):
        code = "002475.SZ"
        pos = dict(code=code, qty=100, price=10, mark=10, day="2026-12-25")
        seed = dict(ledger.initial(50000), day="2026-12-25", position=pos, cash=49000)
        ref = dict(day=daily.START, open=9.8, prev_close=9.8)
        changed = dict(open=9.8, prev_close=10, close=9.9, auction=ref)
        self.assertTrue(daily.advance(seed, {code:changed}, daily.START, {})["action_hold"])
        # 开盘核验失败不能掩盖持仓的前收冲突。
        cleared = daily.advance(seed, {code:dict(changed, open=None)}, daily.START, {})
        self.assertTrue(cleared.get("action_hold"))
        with self.assertRaises(ValueError):
            daily.advance(cleared, {}, "2026-12-29", {})
        s = daily.advance(seed, {code:dict(div=.2, close=9.8)}, daily.START, {})
        self.assertTrue(s["action_hold"])
        self.assertEqual(s["equity"], 50000)
        self.assertFalse(s["order"])
        with self.assertRaises(ValueError):
            daily.advance(s, {}, "2026-12-29", {})


class ReturnTarget(unittest.TestCase):
    def result(self, day, equity, **changes):
        record = dict(day=day, state=dict(equity=equity, total_fees=125.0),
                      main=dict(day=daily.EXIT, position=None),
                      bj=dict(day=daily.EXIT, position=None), hk=dict(day=daily.EXIT))
        return daily.return_target(dict(record, **changes))

    def test_strict_threshold_and_net_account(self):
        low = self.result(daily.END, 112495.16)
        high = self.result(daily.END, 112495.17)
        self.assertEqual(high["days"], 62)
        self.assertEqual(high["minimum_equity"], 112495.17)
        self.assertEqual(high["net_profit"], 12495.17)
        self.assertEqual(low["shortfall"], 0.01)
        self.assertFalse(low["met"])
        self.assertTrue(high["met"])
        self.assertLess(low["annualized"], 1)
        self.assertGreater(high["annualized"], 1)

    def test_period_and_unsettled(self):
        for day, elapsed in ((daily.ZERO, 0), (daily.START, 1), ("2027-02-27", 62)):
            g = self.result(day, 113000)
            self.assertEqual(g["elapsed"], elapsed)
            self.assertIsNone(g["met"])
            self.assertIsNone(g["annualized"])
        for kwargs in [dict(main=dict(day=daily.EXIT, position={"qty":200})),
                       dict(bj=dict(day="2027-02-25")), dict(hk=dict(day=None)),
                       dict(hk=dict(day=daily.EXIT, unsettled=[{}])),
                       dict(hk=dict(day=daily.EXIT, custody="1810.HK")),
                       dict(hk=dict(day=daily.EXIT, position={"qty":200}))]:
            incomplete = self.result(daily.END, 113000, **kwargs)
            self.assertIsNone(incomplete["met"])
            self.assertIsNone(incomplete["annualized"])
            self.assertIn("待核验", incomplete["status"])

    def test_report_goal_is_shared_and_seed_stays_immutable(self):
        seed = Path(__file__).resolve().parents[2] / "paper/2026-12-27.json"
        row = json.loads(seed.read_text())
        with TemporaryDirectory() as folder:
            out = Path(folder)
            daily.render(row, [], out)
            self.assertEqual((out / "paper" / seed.name).read_bytes(), seed.read_bytes())
            out = out / "final"
            row = dict(row, day=daily.END)
            live = daily.render(row, [], out)
            saved = json.loads((out / "paper" / f"{daily.END}.json").read_text())
            self.assertEqual(live["goal"], saved["goal"])
            self.assertIsNone(live["goal"]["met"])
            for p in (out / "reports").rglob("*.md"):
                self.assertIn("112,495.17", p.read_text())
                self.assertIn("待核验", p.read_text())
