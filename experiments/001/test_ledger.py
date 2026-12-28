import json
import unittest
from ledger import initial, pick, step, bands

A, B, C = "002371.SZ", "300024.SZ", "688202.SS"
D1, D2, D3, D4 = [f"2025-01-0{d}" for d in (6, 7, 8, 9)]


def bar(day, code=A, price=10, close=10, prev=10, volume=10000):
    lower, upper = bands(prev, 10 if code == A else 20)
    return dict(open=price, close=close, prev_close=prev, volume=volume,
                auction=dict(day=day, open=price, prev_close=prev, volume=volume,
                             lower=lower, upper=upper))


class LedgerTests(unittest.TestCase):
    def first(self, code=A, price=10):
        return step(initial(), D1, {code: bar(D1, code, close=price)}, {code:.6})

    def test_precommitted_quantity_net_cost_and_lag(self):
        one = self.first()
        self.assertFalse(one["trades"])
        self.assertEqual(one["order"]["limit"], 10.20)
        self.assertEqual(one["order"]["qty"], 1900)
        cheaper = step(one, D2, {A:bar(D2, price=9.10)}, {})
        self.assertEqual(cheaper["position"]["qty"], 1900)
        two = step(one, D2, {A:bar(D2, close=9.6)}, {})
        buy, = two["trades"]
        self.assertEqual((buy["side"], buy["signal_day"], buy["qty"]), ("buy", D1, 1900))
        self.assertEqual((buy["commission"], buy["transfer"], buy["stamp"],
                          buy["slippage"], buy["fees"]), (5.7, .19, 0, 9.5, 15.39))
        self.assertEqual(two["equity"], 99224.61)
        three = step(two,D3,{A:bar(D3,price=10.40,prev=9.6)}, {})
        self.assertEqual(three["trades"][0]["stamp"],9.88)
        self.assertEqual(three["cash"],100718.72)
        self.assertEqual(three["total_fees"],41.28)
        self.assertEqual(json.loads(json.dumps(three, allow_nan=False)),three)

    def test_equal_to_limit_uncertain_or_missing_does_not_fill(self):
        for price in [9, 11, 10.20, 10.21, 10.001]:
            self.assertFalse(step(self.first(),D2,{A:bar(D2,price=price)}, {})["trades"])
        for event in (None, {}, {"day":D3}, {"volume":1}, {"prev_close":9.9}, {"upper":12}, {"open":9.8}):
            data=bar(D2)
            if event:
                data["auction"].update(event)
            else:
                data["auction"]=event
            self.assertFalse(step(self.first(),D2,{A:data},{})["trades"])
        self.assertFalse(step(self.first(),D2,{A:bar(D2,prev=9.99)},{})["trades"])

    def test_no_intraday_round_trip_or_sale_funded_switch(self):
        two = step(self.first(),D2,{A:bar(D2),B:bar(D2,B)}, {B:.9})
        self.assertEqual([x["side"] for x in two["trades"]],["buy"])
        self.assertEqual(two["order"]["side"],"sell")
        three = step(two,D3,{A:bar(D3),B:bar(D3,B)}, {B:.78})
        self.assertEqual([x["side"] for x in three["trades"]],["sell"])
        self.assertIsNone(three["position"])
        four = step(three,D4,{B:bar(D4,B)}, {})
        self.assertEqual(four["trades"][0]["code"],B)
        self.assertEqual(four["trades"][0]["signal_day"],D3)
        late = dict(two,position=dict(two["position"],day=D3))
        self.assertFalse(step(late,D3,{A:bar(D3)}, {})["trades"])

    def test_board_minimum_fee_floor_and_price_tick(self):
        self.assertEqual(bands(10.05,10),(9.05,11.06))
        for code,price,qty in ((A,150,100),(C,150,0),(C,75,200),(B,11,1700)):
            plan=self.first(code,price)
            result=step(plan,D2,{code:bar(D2,code,price,price,price)}, {})
            self.assertEqual((result["position"] or {}).get("qty",0),qty)
            if qty and price>11:
                self.assertEqual(result["trades"][0]["commission"],5)

    def test_roll_or_failed_exit(self):
        two=step(self.first(),D2,{A:bar(D2)}, {A:.75})
        self.assertIsNone(two["order"])
        three=step(two,D3,{A:bar(D3)}, {B:.75})
        result=step(three,D4,{A:bar(D4,price=9),B:bar(D4,B)}, {})
        self.assertFalse(result["trades"])
        self.assertEqual(result["position"]["code"],A)

    def test_corrupt_order_rejected(self):
        seed = self.first()
        for change in (dict(limit=10.185),dict(qty=100),dict(side="sell"),dict(day=D2)):
            with self.assertRaises(ValueError):
                step(dict(seed,order=dict(seed["order"],**change)), D2, {A:bar(D2)}, {})

    def test_threshold_universe_clock(self):
        self.assertEqual(pick(D1,{B:.7,A:.7})["code"],A)
        self.assertIsNone(pick(D1,{B:.5}))
        one=self.first()
        for day,signal in ((D1,{}),("2025-01-11",{}),(D2,{"^SOX":.55}),(D2,{A:float("nan")})):
            with self.assertRaises(ValueError):
                step(one,day,{},signal)
