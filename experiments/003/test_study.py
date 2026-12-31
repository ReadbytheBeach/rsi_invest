"""时间边界、交易约束及等待归因。只使用合成数据。"""

from copy import deepcopy
from datetime import date, timedelta
import unittest

import study

rule, cycles = study.rule, study.cycles
A, B = "600362.SS", "601088.SS"


def record(day, equity=50000, p=0.51):
    main = dict(day=day, equity=equity, trades=[], order=None)
    return dict(day=day, main=main, own=dict(day=day, equity=50000), signals={A: p})


def order(row):
    row["main"]["order"] = dict(day=row["day"], code=A, qty=100, side="buy")


class ResearchTest(unittest.TestCase):
    def test_loss_alone_is_not_a_trigger(self):
        self.assertEqual(rule.relation((100, 100), (90, 80)), 0)
        self.assertEqual(rule.relation((100, 200), (90, 180)), 0)
        self.assertEqual(rule.relation((100, 200), (101, 209)), 0)
        self.assertEqual(rule.relation((100, 200), (90, 181)), -1)
        self.assertEqual(rule.relation((100, 200), (110, 202)), 1)

    def test_state_keeps_watching_after_a_pause(self):
        points = [(100, 100)] * 20 + [(90, 100), (100, 100), (101, 100)]
        modes = rule.regimes(points)
        self.assertEqual(modes, [None] * 20 + ["paused", "paused", "active"])
        self.assertEqual(rule.regimes(points + [None] + [(80, 80)] * 20)[-21:], [None] * 21)
        for i in range(len(points)):
            self.assertEqual(modes[:i], rule.regimes(points[:i]))

    def test_nonoverlap_and_maturity(self):
        points = [(100, 100)] * 20 + [(90, 100)] * 5 + [(80, 100)] * 5 + [(100, 100)]
        blocks = list(rule.segments(points, rule.regimes(points)))
        self.assertEqual(
            blocks, [(20, "paused", "bad"), (25, "paused", "other"), (30, "paused", "pending")]
        )
        points[21] = None
        self.assertEqual(rule.counts(rule.segments(points, rule.regimes(points)))["missing"], 3)

    def test_bootstrap_handles_missing_segments(self):
        blocks = [(i, "active", "other") for i in range(20)]
        self.assertNotIn("interval", study.score_blocks(blocks))
        blocks[::2] = [(i, "paused", "bad") for i in range(10)]
        self.assertEqual(study.score_blocks(blocks)["interval"], [1.0, 1.0])

    def test_strict_threshold_streak_and_changed_winner(self):
        a = study.ledger.pick("d", {A: 0.52})
        b = study.ledger.pick("d", {B: 0.51})
        self.assertEqual(rule.pace(a, b), "wait")
        self.assertEqual(rule.pace(a, a), "confirmed")
        self.assertEqual(rule.pace(study.ledger.pick("d", {A: 0.52001}), None), "fast")
        self.assertEqual(rule.pace(study.ledger.pick("d", {A: 0.50}), a), "cash")

    def test_veto_is_entry_only_and_never_liquidates(self):
        days = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]
        quote = dict(open=10.0, close=10.0, prev_close=10.0, volume=10000, div=0, split=1)
        bars = {d: {A: quote} for d in days}
        scores = dict(zip(days, [{A: 0.51}, {A: 0.53}, {}, {}]))
        rows = cycles.replay(scores, bars, 0.5, False, entry_days={days[0]})
        self.assertEqual([r["trade"] for r in rows], ["", "buy", "", "sell"])
        self.assertEqual([r["held"] for r in rows], ["", A, A, ""])
        later = cycles.replay(scores, bars, 0.5, False, entry_days={days[1]})
        self.assertEqual([r["trade"] for r in later], ["", "", "buy", "sell"])
        never = cycles.replay(scores, bars, 0.5, False, entry_days=set())
        self.assertTrue(all(x["equity"] == 100000 for x in never))

    def test_costed_round_attribution_not_netting_unfilled(self):
        plans = [A, None, None, A, None, None]
        rows = [
            dict(equity=v, held=A if t == "buy" else "", trade=t)
            for v, t in [(100, ""), (99, "buy"), (97, "sell"), (97, ""), (97, ""), (97, "")]
        ]
        a = study.match_rounds(rows, plans, ["wait"] * 6, plans)
        self.assertEqual((a["closed"], a["unfilled"], a["saved"]), (1, 1, 3))
        b = rule.attribution([(True, 350), (False, -100), (True, 0)])
        self.assertEqual((b["skipped"], b["missed"], b["saved"], b["flat"]), (2, 3.5, 0, 1))

    def test_daily_missing_and_holiday_dates(self):
        rows = [record("2026-12-28"), record("2026-12-29"), record("2026-12-30")]
        order(rows[-1])
        rows.append(record("2026-12-31"))
        order(rows[-1])
        rows.append(record("2027-01-01"))
        s = rule.review(rows)
        self.assertEqual((s["action"], s["streak"], s["asof"]), ("closed", 4, "2026-12-31"))
        self.assertEqual(s["pace"]["pending"], 1)
        self.assertEqual(s["pace"]["unfilled"], 0)
        self.assertEqual(rule.review(rows[:-1])["action"], "confirmed")
        del rows[2]
        self.assertEqual(rule.review(rows[:-1])["action"], "wait")
        self.assertEqual(rule.review(rows[:-1])["streak"], 1)
        with self.assertRaises(ValueError):
            rule.review(rows[::-1])

    def test_unverified_missing_and_blocked(self):
        r = record(rule.START)
        self.assertEqual(rule.review([r])["action"], "blocked")
        r["main"]["unverified"] = True
        self.assertEqual(rule.review([r])["action"], "missing")
        self.assertEqual(rule.review([r])["blocked"], 0)
        r = record(rule.START)
        order(r)
        self.assertEqual(rule.review([r, record("2027-01-05")])["pace"]["missing"], 1)
        self.assertEqual(rule.review([r, record("2027-01-04")])["pace"]["unfilled"], 1)

    def test_only_score_after_settlement_and_do_not_update_source(self):
        r, b, s = record(rule.START), record("2027-01-04", 50001), record("2027-01-05", 50002.13)
        order(r)
        b["main"].update(
            position=dict(code=A),
            trades=[dict(day=b["day"], code=A, qty=100, side="buy", signal_day=r["day"])],
        )
        s["main"]["trades"] = [dict(day=s["day"], code=A, side="sell")]
        rows = [r, b, s]
        frozen = deepcopy(rows)
        self.assertEqual(rule.review(rows[:2])["pace"]["open"], 1)
        outcome = rule.review(rows)
        self.assertEqual((outcome["pace"]["closed"], outcome["pace"]["missed"]), (1, 2.13))
        self.assertIn("2.13 元", rule.markdown(outcome))
        self.assertEqual(rows, frozen)
        rows[2]["main"]["equity"] = 49998
        revised = rule.review(rows)
        self.assertEqual(revised["pace"]["saved"], 2)
        self.assertNotEqual(outcome["inputs_sha256"], revised["inputs_sha256"])

    def test_forward_uses_sealed_sessions_not_calendar_days(self):
        day = date(2026, 12, 28)
        rows = []
        while len(rows) < 26:
            if rule.bj._session(day):
                rows.append(record(str(day), equity=50000 - len(rows)))
            day += timedelta(days=1)
        self.assertEqual(rule.review(rows[:20])["mode"], None)
        self.assertEqual(rule.review(rows[:21])["mode"], "paused")
        self.assertEqual(rule.review(rows[:25])["edge"]["pending"], 1)
        self.assertEqual(rule.review(rows)["edge"]["paused"], dict(n=1, bad=1))
        rows[-3]["own"]["unverified"] = True
        self.assertEqual(rule.review(rows)["edge"]["paused"]["n"], 0)
