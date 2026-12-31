"""使用合成日线检查边界、名单与时序。"""

import unittest
import screen

UP = [100, 105, 99, 105]
DOWN = [100, 101, 98, 99]


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.bars = {s: DOWN for s in screen.CODES}
        self.one = sorted(next(iter(screen.GROUPS.values())))
        for s in self.one[:4]:
            self.bars[s] = UP

    def test_membership_and_minimum(self):
        self.assertEqual((len(screen.CODES), len(screen.NAMES)), (199, 48))
        self.assertFalse(any(c.endswith("BJ") or c == "600837.SS" for c in screen.CODES))
        with self.assertRaises(ValueError):
            screen.select({"920185.BJ": UP})
        for bar in ([1, 1, 1, 1], [100, 101, 99, 102], [100, 101, 0, 99], [1.0, 2, 1, 2]):
            self.assertFalse(screen.valid(bar))
        background = sorted(set(screen.CODES) - screen.NAMES.keys())
        for s in background[:39]:
            del self.bars[s]
        self.assertTrue(screen.select(self.bars)["picks"])
        del self.bars[background[39]]
        self.assertFalse(screen.select(self.bars)["picks"])

    def test_positive_majority_close_position_and_order(self):
        choice = screen.select(self.bars)["picks"]
        self.assertEqual([r["code"] for r in choice], self.one[:1])
        self.bars[self.one[0]] = [100, 120, 99, 106]
        self.assertEqual(screen.select(self.bars)["picks"][0]["code"], self.one[1])
        self.bars[self.one[0]] = DOWN
        self.assertFalse(screen.select(self.bars)["picks"])
        for code in self.one[3:]:
            del self.bars[code]
        self.assertFalse(screen.select(self.bars)["picks"])

    def test_strength_cut_and_daily_cap(self):
        self.assertFalse(
            screen.select(
                {
                    s: [100, 106, 99, 106] if s not in screen.NAMES else self.bars[s]
                    for s in self.bars
                }
            )["picks"]
        )
        all_up = {s: UP for s in self.bars}
        sample = screen.select(all_up)["picks"]
        self.assertEqual(len(sample), 5)
        self.assertEqual(len({p["group"] for p in sample}), 5)
        self.assertEqual(screen.select(dict(reversed(list(all_up.items()))))["picks"], sample)

    def test_next_session_does_not_change_selection(self):
        plan = screen.select(self.bars)
        future = {s: DOWN for s in self.one[:4]}
        future[self.one[0]] = UP
        self.assertAlmostEqual(screen.score(plan, future)[self.one[0]], 0.06)
        del future[self.one[3]]
        self.assertEqual(screen.score(plan, future), {})
        self.assertEqual(plan, screen.select(self.bars))
