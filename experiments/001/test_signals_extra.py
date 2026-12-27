import json
from pathlib import Path
import unittest
from unittest.mock import patch

import signals_extra as extra


class ExtraTests(unittest.TestCase):
    def test_news_uses_only_day_and_deduplicates(self):
        article = "2026-12-25&nbsp;10:30 <a href='https://example.org'>增长但亏损</a>"
        raw = ('<title>北方华创(002371)</title><div class="datelist">'
               + article * 2 + "</div>").encode("gb18030")
        items = extra.headlines(raw, "002371.SZ")
        self.assertNotIn("增长", str(items))
        sample = {"002371.SZ": {"headlines": {"items": items}}}
        self.assertEqual(extra.summarize("2026-12-25", sample)["002371.SZ"],
                         dict(news=1, positive=1, negative=1, net=None))
        self.assertIsNone(extra.summarize("2026-12-24", sample)["002371.SZ"]["news"])
        with self.assertRaises(ValueError):
            extra.headlines(raw, "688981.SS")

    def test_funds_missing_zero_and_sign(self):
        raw = json.dumps({"data": {"code": "688981", "market": 1, "klines": [
            "2026-12-21,-1340,0,0,-1000,-340", "2026-12-22,0,0,0,0,0",
            "2026-12-23,-,0,0,0,0", "2026-12-24,3000,0,0,1,2"]}})
        self.assertEqual(extra.funds(raw, "688981.SS"), {"2026-12-21": -1340, "2026-12-22": 0})
        with self.assertRaises(ValueError):
            extra.funds(raw, "688981.SZ")

    @patch("signals_extra.Path.mkdir", side_effect=OSError)
    @patch("signals_extra.subprocess.run", side_effect=OSError)
    def test_outage(self, offline, readonly):
        result = extra.observe("2026-12-25", Path("."))
        self.assertEqual(set(result), set(extra.STOCKS))
        self.assertTrue(all(v is None for item in result.values() for v in item.values()))


if __name__ == "__main__":
    unittest.main()
