import unittest
from xml.etree import ElementTree as ET

from charts import render


class ChartTest(unittest.TestCase):
    def chart(self, series, changes, weekly=True, title="模拟账户"):
        svg = render("2026-12-27", series, changes, weekly, title)
        root = ET.fromstring(svg)
        self.assertNotIn("NaN", svg)
        self.assertFalse(root.findall(".//{*}script"))
        return root, "".join(root.itertext())

    def test_single_and_missing(self):
        root, text = self.chart([("2026-12-27", 100000)], {"能源": None, "机器人": 0})
        self.assertIn("本周样本股", text)
        self.assertIn("仅有一个观测点", text)
        self.assertIn("无报价", text)
        self.assertIn("0.00%", text)
        self.assertEqual(len(root.findall(".//{*}circle")), 1)
        self.assertFalse(root.findall(".//{*}polyline"))

    def test_flat_and_empty(self):
        series = [("2026-12-25", 10), ("2026-12-26", 10)]
        root, text = self.chart(series, {"上涨<1%": .00001, "缺失": float("nan")}, False)
        self.assertIn("当日样本股", text)
        self.assertIn("+<0.01%", text)
        self.assertIn("无报价", text)
        points = root.find(".//{*}polyline").get("points").split()
        self.assertEqual(points[0].split(",")[1], points[1].split(",")[1])
        self.assertIn("暂无账户", self.chart([], {})[1])

    def test_extremes(self):
        changes = {"原材料 & 能源<产业>公司": -1, "AI 制药": 2, "模型": 1}
        root, text = self.chart([("2025-01-01", 0), ("2025-01-02", 1234567.89)],
                                changes, True, "历史回放")
        self.assertIn("区间样本股", text)
        self.assertIn("原材料 & 能源<产业>公司", text)
        self.assertIn("+200.00%", text)
        self.assertIn("-100.00%", text)
        for rect in root.findall(".//{*}rect[@height='16']"):
            x, w = float(rect.get("x")), float(rect.get("width"))
            self.assertTrue(223 <= x <= x + w <= 793)
        with self.assertRaises(ValueError):
            self.chart([("2026-12-27", float("inf"))], {})


if __name__ == "__main__":
    unittest.main()
