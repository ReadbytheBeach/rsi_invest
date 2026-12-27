import json
import unittest

from ledger import initial, pick, step


A, B, C = "002371.SZ", "300024.SZ", "688202.SS"
D1, D2, D3, D4 = [f"2025-01-0{d}" for d in (6, 7, 8, 9)]


def bar(price=10, close=10, prev=10, volume=10000):
    return dict(open=price, close=close, prev_close=prev, volume=volume)


class LedgerTests(unittest.TestCase):
    def test_first_plan_and_tie(self):
        self.assertEqual(pick(D1, {C: 0.7, A: 0.7}), dict(day=D1, code=A, probability=0.7))
        self.assertIsNone(pick(D1, {}))

    def test_lag_sizing_fee_and_next_open_exit(self):
        one = step(initial(), D1, {B: bar()}, {B: 0.56, A: 0.60})
        self.assertIsNone(one["position"])
        self.assertEqual(one["pending"]["code"], A)
        two = step(one, D2, {A: bar(close=9.6)}, {})
        buy, = two["trades"]
        self.assertEqual((buy["side"], buy["signal_day"], buy["qty"]), ("buy", D1, 1900))
        self.assertEqual((buy["commission"], buy["transfer"], buy["stamp"],
                          buy["slippage"], buy["fees"]), (5.7, 0.19, 0, 9.5, 15.39))
        self.assertEqual(two["equity"], 99224.61)
        self.assertAlmostEqual(two["drawdown"], 0.0077539)
        three = step(two, D3, {A: bar(10.40, prev=9.6)}, {})
        sell, = three["trades"]
        self.assertEqual((sell["side"], sell["stamp"]), ("sell", 9.88))
        self.assertEqual(three["cash"], 100718.72)
        self.assertEqual(three["total_fees"], 41.28)
        self.assertEqual(three["total_return"], 0.0071872)
        self.assertEqual(three["drawdown"], 0.0)
        self.assertEqual(three["max_drawdown"], two["drawdown"])
        self.assertIsNone(three["position"])
        self.assertEqual(json.loads(json.dumps(three, allow_nan=False)), three)

    def test_suspension_defers_exit_and_cancels_other_buy(self):
        one = step(initial(), D1, {}, {A: 0.6})
        two = step(one, D2, {A: bar()}, {B: 0.7})
        three = step(two, D3, {B: bar()}, {})
        self.assertEqual(three["equity"], two["equity"])
        self.assertEqual(three["trades"], [])
        self.assertEqual(three["position"]["code"], A)
        self.assertIsNone(three["pending"])
        four = step(three, D4, {A: bar(), B: bar()}, {})
        self.assertEqual([t["side"] for t in four["trades"]], ["sell"])
        self.assertIsNone(four["position"])

    def test_roll_and_switch(self):
        one = step(initial(), D1, {}, {A: 0.6})
        two = step(one, D2, {A: bar()}, {A: 0.7})
        three = step(two, D3, {A: bar(close=10.3)}, {B: 0.7})
        self.assertEqual(three["trades"], [])
        self.assertEqual(two["position"]["mark"], 10)
        self.assertEqual(three["position"]["mark"], 10.3)
        four = step(three, D4, {A: bar(), B: bar()}, {})
        self.assertEqual([t["code"] for t in four["trades"]], [A, B])
        self.assertEqual(four["trade_count"], 3)
        self.assertEqual(four["position"]["code"], B)

    def test_limit_missing_or_zero_volume_buy_expires(self):
        for code, opening in ((A, bar(11)), (A, bar(9)), (B, bar(12)),
                              (C, bar(8)), (C, bar(volume=0)), (B, bar(prev=None)),
                              (A, bar(float("nan"))), (A, {})):
            with self.subTest(code=code, opening=opening):
                one = step(initial(), D1, {}, {code: 0.6})
                two = step(one, D2, {code: opening}, {})
                self.assertIsNone(two["pending"])
                self.assertIsNone(two["position"])
                self.assertEqual(two["cash"], 100000)

    def test_board_minimum_and_fee_floor(self):
        for code, price, qty in ((A, 150, 100), (C, 150, 0), (C, 75, 200), (B, 11, 1800)):
            one = step(initial(), D1, {}, {code: 0.6})
            two = step(one, D2, {code: bar(price, price, 10 if code == B else price)}, {})
            self.assertEqual((two["position"] or {}).get("qty", 0), qty)
            if qty and price > 11:
                self.assertEqual(two["trades"][0]["commission"], 5)

    def test_threshold_universe_and_time(self):
        one = step(initial(), D2, {}, {A: 0.50})
        self.assertIsNone(one["pending"])
        for day, signal in ((D1, {}), (D2, {}), (D3, {"^SOX": 0.9}),
                            (D3, {A: float("nan")}), (D3, {A: 1.1})):
            with self.assertRaises(ValueError):
                step(one, day, {}, signal)


if __name__ == "__main__":
    unittest.main()
