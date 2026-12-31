"""合成账本与公告，验证收盘决策和跨日封存。"""
from copy import deepcopy
from datetime import date
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import bj
import book
import decisions
import hk
import ledger
import portfolio


FRI, SAT, SUN, MON = "2027-01-22", "2027-01-23", "2027-01-24", "2027-01-25"
A, B, H = "002475.SZ", "920593.BJ", "1810.HK"
CLEAR = dict(day=FRI, observed_at=FRI+"T18:42:00+08:00", checked=[A, B], events=[])


def plans(p=.52):
    main = ledger.step(ledger.initial(50000), FRI, {A: dict(close=10)}, {A: p})
    north = ledger.step(ledger.initial(15000), FRI, {B: dict(close=10)}, {B: p}, bj.LIMITS)
    north["probabilities"] = {B: p}
    south = dict(hk.initial(), day=FRI, report_day=FRI, next=MON, target=H, scores={H: p})
    return dict(day=FRI, main=main, own=deepcopy(main), bj=north, hk=south,
                signals={A: p}, changes={}, state=dict(equity=100000))


def losses(*markets):
    return [dict(market=market, side="卖出", day=f"2027-01-{d:02d}", return_rate=-.01,
                 due=f"2027-01-{d+2:02d}") for market in markets for d in (4, 6, 11, 13, 18)]


def assess_with(row, trades):
    with patch.object(portfolio, "transactions", return_value=(trades, {})):
        decisions.assess(row, [], CLEAR)


def read(payload):
    with patch.object(Path, "read_bytes", return_value=json.dumps(payload).encode()):
        return decisions.read_alerts(Path("."), FRI)


class DecisionTests(unittest.TestCase):
    def setUp(self):
        # 该组固定用 1 月三市场均已开放的合成情景。
        self.enterContext(patch.object(bj, "RESUME_ON", date(2027, 1, 4)))

    def test_strict_threshold_and_independent_markets(self):
        for key, (market, _) in portfolio.MARKETS.items():
            for p in (.52, .520001):
                with self.subTest(market=market, p=p):
                    row = plans(p)
                    assess_with(row, losses(market))
                    for k in ("main", "own", "bj", "hk"):
                        affected = ("main" if k == "own" else k) == key
                        rule = row[k]["entry_rule"]
                        self.assertEqual(rule["threshold"], .52 if affected else .50)
                        self.assertEqual(rule["blocked"], affected and p == .52)
                        self.assertEqual(row[k]["target" if k == "hk" else "order"] is None,
                                         rule["blocked"])

    def test_unconfirmed_hk_settlement_does_not_count(self):
        trades = losses("港股通")
        for stale in (False, True):
            row = plans()
            if stale:
                row["hk"]["report_day"] = "2027-01-19"
            else:
                row["hk"]["unsettled"] = [dict(due="2027-01-20")]
            assess_with(row, trades)
            self.assertEqual(row["policy"]["review"]["港股通"]["n"], 4)
            self.assertEqual(row["hk"]["target"], H)

    def test_announcement_only_blocks_affected_stock(self):
        event = dict(code=B, day="2027-01-16", kind="不可抗力风险",
                     source="https://static.cninfo.com.cn/finalpage/2027-01-16/1234.PDF")
        row = plans()
        decisions.assess(row, [], read(dict(CLEAR, events=[event])))
        self.assertIsNone(row["bj"]["order"])
        self.assertIn(event["kind"], portfolio.veto(row["bj"]))
        self.assertIn(event["source"], decisions.summary(row))
        self.assertTrue(row["main"]["order"])
        instruction = "次日买入。"
        detail = dict(markdown=instruction, instruction=instruction)
        self.assertNotIn(instruction, decisions.market_text(row, "bj", detail))
        for day in ("2027-01-15", "2027-01-23"):
            bad = dict(event, day=day, source=event["source"].replace(event["day"], day))
            self.assertIsNone(read(dict(CLEAR, events=[bad])))
        self.assertIsNone(read(dict(CLEAR, events=[dict(event, source="https://example.org")])))

    def test_missing_alerts_and_observation_cutoff(self):
        with patch.object(Path, "read_bytes", side_effect=FileNotFoundError):
            self.assertIsNone(decisions.read_alerts(Path("."), FRI))
        for stamp in (FRI+"T18:41:59+08:00", FRI+"T18:45:00+08:00",
                      FRI+"T18:42:00", "2027-01-21T18:44:00+08:00"):
            self.assertIsNone(read(dict(CLEAR, observed_at=stamp)))
        self.assertTrue(read(dict(CLEAR, observed_at=FRI+"T10:44:59+00:00")))
        row = plans()
        decisions.assess(row, [], None)
        for key in ("main", "own", "bj"):
            self.assertIsNone(row[key]["order"])
            self.assertIn("公告覆盖不足", portfolio.veto(row[key]))
        self.assertEqual(row["hk"]["target"], H)

    def test_shock_counts_only_six_mainland_sample_falls(self):
        for n in (5, 6):
            row = plans()
            row["changes"] = dict.fromkeys(list(book.NAMES)[:n], -.03)
            row["changes"].update({B: -.10, H: -.1, "688202.SS": None})
            decisions.assess(row, [], CLEAR)
            self.assertEqual(row["policy"]["fallen"], n)
            self.assertEqual(row["policy"]["shock"], n == 6)
            for key in ("main", "own", "bj", "hk"):
                self.assertEqual(row[key]["entry_rule"]["blocked"], n == 6)

    def test_sells_survive_shock_and_missing_alerts(self):
        row = plans()
        row["changes"] = dict.fromkeys(book.NAMES, -.05)
        for key, code, limits in (("main", A, ledger.LIMITS), ("bj", B, bj.LIMITS)):
            state = row[key]
            state.update(pending=None, position=dict(code=code, day="2027-01-21", qty=100, mark=10))
            state["order"] = ledger.prepare(state, {code: dict(close=10)}, limits)
        row["hk"].update(target=None, position=dict(code=H, qty=200))
        before = deepcopy(row)
        decisions.assess(row, [], None)
        for key in ("main", "bj", "hk"):
            self.assertEqual(row[key], before[key])
            self.assertIn("卖出", portfolio.next_plan(row, key, row[key]))

    def test_weekend_cannot_resurrect_veto_or_rewrite_friday_signal(self):
        for p in (.52, .53):
            first = plans(p)
            assess_with(first, losses("沪深", "港股通"))
            frozen = deepcopy(first)
            saturday = dict(first, day=SAT, hk=dict(first["hk"], report_day=SAT, target=H,
                                                     scores={H: .88}))
            decisions.assess(saturday, [first], None)
            sunday = dict(saturday, day=SUN, hk=dict(saturday["hk"], report_day=SUN,
                                                     target=None, next=None, scores={}))
            decisions.assess(sunday, [first, saturday], None)
            self.assertEqual(first, frozen)
            for weekend in (saturday, sunday):
                self.assertEqual(weekend["main"], frozen["main"])
                for field in ("next", "target", "scores", "entry_rule"):
                    self.assertEqual(weekend["hk"][field], frozen["hk"][field])
            if p == .52:
                self.assertIsNone(sunday["hk"]["target"])
                self.assertIsNone(sunday["main"]["order"])
                continue
            quote = dict(day=MON, prev_close=10, open=10, volume=10000, upper=11, lower=9)
            bar = dict(open=10, close=10, volume=20000, prev_close=10, auction=quote)
            main = ledger.step(sunday["main"], MON, {A: bar}, {A: .20})
            south = dict(hk.initial(), day=MON, report_day=MON)
            hk._book(south, date.fromisoformat(MON), H, "buy", 25, .86, "open")
            monday = dict(sunday, day=MON, main=main, hk=south, signals={A: .20})
            log, _ = portfolio.transactions([first, saturday, sunday, monday])
            self.assertEqual(len(log), 2)
            for t in log:
                self.assertEqual((t["signal_day"], t["probability"], t["threshold"]), (FRI, p, .52))
                self.assertIn("52%", t["reason"])

    def test_hk_veto_expires_after_next_session(self):
        friday = plans()
        assess_with(friday, losses("港股通"))
        south = hk.simulate(friday["hk"], date.fromisoformat(MON), {}, {}, {}, {})
        south.update(target=None, scores={H: .49})
        monday = dict(friday, day=MON, hk=south)
        decisions.assess(monday, [friday], None)
        self.assertFalse(portfolio.veto(monday["hk"]))
        self.assertTrue(portfolio.veto(friday["hk"]))

    def test_old_plan_and_inconsistent_fill(self):
        # 旧版记录没有 entry_rule，仍按封存时的 50% 执行。
        old = plans(.51)
        trade = ledger._trade(MON, A, "buy", old["main"]["order"]["qty"], 10, FRI)
        monday = dict(old, day=MON, signals={A: .88}, main=dict(old["main"], trades=[trade]))
        log, _ = portfolio.transactions([old, monday])
        self.assertEqual((log[0]["threshold"], log[0]["probability"]), (.50, .51))
        for p in (.51, .53):
            revised = plans(p)
            assess_with(revised, losses("沪深"))
            if p > .52:
                revised["signals"] = {A: .57}
            with self.assertRaises(ValueError):
                portfolio.transactions([revised, monday])


if __name__ == "__main__":
    unittest.main()
