import unittest
from xml.etree import ElementTree as ET

import allocation


def example(active=False):
    rows = []
    for name, capital in (("沪深", 50000), ("北交所", 15000), ("港股通", 35000)):
        rows.append(dict(name=name, capital=capital, equity=capital, available=capital, held=0,
                         pending_value=0, day_pnl=0, net_pnl=0, fees=0, trade_count=0, stale=False))
    if active:
        rows[0].update(equity=49500, available=39600, held=9900, day_pnl=-123.45,
                       net_pnl=-500, fees=17.9, trade_count=3)
        rows[2].update(equity=35500, available=28000, pending_value=7500, day_pnl=468.80,
                       net_pnl=500, fees=125.36, trade_count=4, stale=True)
    totals = {k: sum(row[k] for row in rows) for k in
              ("equity", "available", "held", "pending_value", "day_pnl", "net_pnl", "fees", "trade_count")}
    return dict(day="2026-12-28", phase="盘后账本" if active else "盘前快照",
                markets=rows, stale=active, **totals)


class AllocationTest(unittest.TestCase):
    def inspect(self, data):
        svg = allocation.render(data)
        root = ET.fromstring(svg)
        self.assertFalse(root.findall(".//{*}script"))
        self.assertNotIn("href", svg)
        for rect in root.findall(".//{*}rect"):
            width, x = float(rect.get("width")), float(rect.get("x"))
            self.assertTrue(0 <= x <= x + width <= 1000)
        return list(root.itertext())

    def test_all_cash(self):
        data = example()
        text = self.inspect(data)
        for value in ("50.00%", "15.00%", "35.00%", "100.00%", "实际仓位  0.00%", "0 笔"):
            self.assertIn(value, text)
        self.assertNotIn("估值待核验", text)
        self.assertEqual(allocation.render(data), allocation.render(example()))

    def test_settlement_profit_and_stale(self):
        text = self.inspect(example(True))
        for value in ("估值待核验", "20.00%", "7.50%", "82.60%", "实际仓位  9.90%",
                      "+345.35", "-123.45", "+500.00", "7 笔", "143.26"):
            self.assertIn(value, text)

    def test_zero_equity_escape_and_invalid(self):
        data = example()
        data["phase"] = "测试 <图> & <script>"
        data["equity"] = data["available"] = 0
        for row in data["markets"]:
            row["equity"] = row["available"] = 0
        self.assertIn("实际仓位  —", self.inspect(data))
        data["fees"] = float("nan")
        with self.assertRaises(ValueError):
            allocation.render(data)
        with self.assertRaises(ValueError):
            allocation.render(dict(example(), markets=[]))


if __name__ == "__main__":
    unittest.main()
