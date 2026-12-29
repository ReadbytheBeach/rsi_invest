from datetime import datetime
import json
from tempfile import TemporaryDirectory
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


class FlowTests(unittest.TestCase):
    symbol = "601088.SS"
    day = "2026-12-29"
    positive = ("20261229", "35.25", "2.00%", "1000", "-3500",
                "2000", "20.00%", "-700", "-7.00%", "-300", "-3.00%")
    negative = ("20261228", "34.56", "1.00%", "1000", "3500",
                "-2000", "-20.00%", "1700", "17.00%", "1300", "13.00%")
    zero = ("20261225", "34.22", "0.00%", "0", "3500",
            "0", "0.00%", "-700", "-7.00%", "700", "7.00%")

    @staticmethod
    def table(*rows):
        def line(tag, values):
            return "<tr>" + "".join(f"<{tag}>{v}</{tag}>" for v in values) + "</tr>"

        header = ("日期", "收盘价", "涨跌幅", "资金净流入", "5日主力净额", "大单(主力)", "中单", "小单")
        return ('<title>中国神华(601088)资金流向_个股行情_同花顺财经</title>'
                '<table class="m_table_3"><thead>' + line("th", header)
                + line("th", ("净额", "净占比") * 3) + "</thead><tbody>"
                + "".join(line("td", r) for r in rows) + "</tbody></table>")

    def test_ths_uses_large_orders_only_and_ignores_commented_rows(self):
        html = self.table(self.positive, self.negative, self.zero, self.positive)
        hidden = self.table(self.negative).split("<tbody>")[1].split("</tbody>")[0]
        html = html.replace("<tbody>", "<tbody><!--\n" + hidden.replace("20261228", "20261229") + "\n-->")
        self.assertEqual(extra.ths_flow(html.encode(), self.symbol),
                         {self.day: 1, "2026-12-28": -1, "2026-12-25": 0})

    def test_ths_rejects_wrong_code_or_header(self):
        html = self.table(self.positive)
        with self.assertRaises(ValueError):
            extra.ths_flow(html.encode(), "688981.SS")
        for old, new in (("大单(主力)", "小单"), ("净占比", "占比"), ("m_table_3", "other")):
            with self.subTest(field=old), self.assertRaises(ValueError):
                extra.ths_flow(html.replace(old, new, 1).encode(), self.symbol)
        with self.assertRaises(ValueError):
            extra.ths_flow(("<!--" + html + "-->").encode(), self.symbol)

    def test_ths_rejects_bad_rows_without_losing_valid_dates(self):
        for column, value in ((3, "999999"), (5, "NaN"), (6, "inf%"), (7, "-inf"), (6, "-20.00%")):
            with self.subTest(column=column, value=value):
                row = list(self.positive)
                row[column] = value
                raw = self.table(row, self.negative).encode()
                self.assertEqual(extra.ths_flow(raw, self.symbol), {"2026-12-28": -1})

    def test_ths_conflicting_large_amounts_exclude_entire_day(self):
        same_sign = (*self.positive[:5], "3000", "30.00%", "-1700", "-17.00%", "-300", "-3.00%")
        for changed in (same_sign, (self.positive[0], *self.negative[1:])):
            raw = self.table(self.positive, changed, self.positive, self.zero).encode()
            self.assertEqual(extra.ths_flow(raw, self.symbol), {"2026-12-25": 0})

    def test_ths_summary_requires_same_day_close_window_and_keeps_net(self):
        data = {"funds": {"items": {self.day: -3456}}}
        snapshot = {self.symbol: data}
        self.assertNotIn("ths_flow", extra.summarize(self.day, snapshot)[self.symbol])
        for ts, expected in (("2026-12-29T15:00:00+08:00", 1), ("2026-12-29T18:59:59+08:00", 1),
                             ("2026-12-29T10:45:00+00:00", 1), ("2026-12-29T14:59:59+08:00", None),
                             ("2026-12-29T19:00:00+08:00", None), ("2026-12-28T18:45:00+08:00", None),
                             ("2026-12-30T18:45:00+08:00", None), ("2026-12-29T18:45:00", None),
                             (None, None)):
            with self.subTest(ts=ts):
                receipt = {"items": {self.day: 1}}
                if ts:
                    receipt["completed"] = ts
                data["ths_flow"] = receipt
                result = extra.summarize(self.day, snapshot)[self.symbol]
                self.assertEqual((result["ths_flow"], result["net"]), (expected, -3456))
        for items, expected in (({self.day: 0}, 0), ({self.day: -1}, -1), ({"2026-12-28": 1}, None),
                                ({self.day: True}, None), ({self.day: 2}, None), ({}, None)):
            data["ths_flow"] = dict(items=items, completed="2026-12-29T18:45:00+08:00")
            self.assertEqual(extra.summarize(self.day, snapshot)[self.symbol]["ths_flow"], expected)
        data["funds"]["completed"] = "2026-12-28T18:45:00+08:00"
        data["ths_flow"] = dict(items={self.day: 1}, completed="2026-12-29T18:45:00+08:00")
        result = extra.summarize(self.day, snapshot)[self.symbol]
        self.assertEqual((result["ths_flow"], result["net"]), (1, None))

    def test_observation_is_independent_and_reproducible(self):
        page = self.table(self.negative, self.positive).encode()

        def fetch(cmd, **kwargs):
            if cmd[-1].endswith("/601088/funds/"):
                return type("Response", (), {"stdout": page})()
            raise OSError

        with (TemporaryDirectory() as t, patch.object(extra, "datetime", wraps=datetime) as clock,
              patch.object(extra.subprocess, "run", side_effect=fetch) as request):
            clock.now.return_value = datetime.fromisoformat(self.day+"T18:45:01+08:00")
            result = extra.observe(self.day, Path(t))
            self.assertEqual(request.call_count, 27)
            self.assertEqual(result[self.symbol]["ths_flow"], 1)
            self.assertIsNone(result[self.symbol]["net"])
            self.assertIsNone(result["688981.SS"]["ths_flow"])
            snapshot, = (Path(t)/"observations").glob("*.json")
            self.assertEqual(extra.summarize(self.day, json.loads(snapshot.read_bytes())), result)
            request.reset_mock()
            no_session = extra.observe(self.day, Path(t), trading=False)
            self.assertEqual(request.call_count, 18)
            self.assertNotIn("ths_flow", no_session[self.symbol])

    def test_funds_rejects_error_response_and_non_string_rows(self):
        line = "2026-12-29,1000,0,0,700,300"
        for rc, rows in ((1, [line]), (-1, [line]), (0, [line, None]), (0, [123]), (0, [{}])):
            raw = json.dumps(dict(rc=rc, data=dict(code="601088", market=1, klines=rows)))
            with self.subTest(rc=rc, rows=rows), self.assertRaises(ValueError):
                extra.funds(raw, self.symbol)

    def test_funds_conflicting_day_cannot_be_restored_by_third_row(self):
        first = "2026-12-29,1000,0,0,700,300"
        rows = [first, "2026-12-29,-1500,0,0,-700,-800", first, "2026-12-28,0,0,0,0,0"]
        raw = json.dumps(dict(rc=0, data=dict(code="601088", market=1, klines=rows)))
        self.assertEqual(extra.funds(raw, self.symbol), {"2026-12-28": 0})


if __name__ == "__main__":
    unittest.main()
