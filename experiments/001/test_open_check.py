"""全部使用合成快照，不访问外网或既有缓存。"""
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import auction
import open_check as oc
from fetch import CN

DAY, CODE = "2026-12-28", "002475.SZ"
NOW = datetime(2026, 12, 28, 18, 45, tzinfo=CN)


def tencent(stamp, op="36.70"):
    fields = [""] * 49
    fields[1:7] = ["立讯精密", "002475", op, "37.06", op, "1500"]
    fields[30], fields[47], fields[48] = "20261228" + stamp, "40.77", "33.35"
    return ('v_sz002475="' + "~".join(fields) + '";').encode("gb18030")


def sina():
    fields = [""] * 34
    fields[:6] = ["立讯精密", "36.700", "37.060", "35.070", "37.020", "35.010"]
    fields[8] = "70000"
    fields[30:33] = [DAY, "15:35:30", "00"]
    return dict(source=oc.URL, captured=NOW.isoformat(),
                text='var hq_str_sz002475="' + ",".join(fields) + '";')


class OpenCheck(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.folder = self.cache / "snapshots" / DAY
        self.folder.mkdir(parents=True)
        self.file = self.folder / (CODE + ".json")
        self.orig = dict(open=38.54, close=35.07, adj=44.0, adj_open=38.54 * 44 / 35.07,
                         volume=80000, prev_close=37.06, div=0, split=1)
        self.yahoo()
        folder = self.cache / "auction" / DAY
        folder.mkdir(parents=True)
        (folder / "092600.txt").write_bytes(tencent("092500"))
        self.second = folder / "092800.txt"
        self.second.write_bytes(tencent("092721"))
        self.evidence = auction.read(self.cache, DAY)[CODE]
        self.clock = patch.object(oc, "_now", return_value=NOW)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)
        download = patch.object(oc, "_download", return_value=sina())
        self.request = download.start()
        self.addCleanup(download.stop)

    def yahoo(self, op=38.54, symbol=CODE):
        meta = dict(symbol=symbol, currency="CNY", exchangeTimezoneName="Asia/Shanghai",
                    instrumentType="EQUITY", dataGranularity="1d")
        q = dict(open=[op], close=[35.07], low=[35.01], high=[37.02])
        item = dict(meta=meta, timestamp=[int(NOW.timestamp())], indicators=dict(quote=[q]))
        self.file.write_text(json.dumps(dict(chart=dict(result=[item]))))

    def check(self):
        return oc.verified_bar(self.folder, CODE, DAY, self.orig, self.evidence)

    def pending(self):
        result = self.check()
        self.assertIsNone(result["open"])
        self.assertIsNone(result["adj_open"])
        self.assertEqual(result["open_check"], oc.PENDING)
        self.assertEqual(result["close"], self.orig["close"])

    def test_valid_daily_is_unchanged_even_at_range_edge(self):
        self.yahoo(op=37.02)
        self.orig.update(open=37.02, adj_open=37.02 * 44 / 35.07)
        (self.second.parent / "092600.txt").write_bytes(tencent("092500", "37.02"))
        self.second.write_bytes(tencent("092721", "37.02"))
        self.evidence = auction.read(self.cache, DAY)[CODE]
        result = self.check()
        self.assertEqual(result, self.orig)
        self.assertIsNot(result, self.orig)
        self.request.assert_not_called()

    def test_identical_price_does_not_turn_into_a_gain_at_float_precision(self):
        self.orig.update(open=36.70, adj=35.07, adj_open=36.70000076)
        self.yahoo(op=36.70000076)
        exact = self.check()
        self.assertEqual(exact["adj_open"], 36.70)
        self.yahoo(op=36.90)
        self.orig.update(open=36.90, adj_open=36.90)
        self.assertEqual(self.check()["adj_open"], exact["adj_open"])

    def test_plausible_conflict_only_repairs_score_never_fill(self):
        self.yahoo(op=36.90)
        self.orig.update(open=36.90, adj_open=36.90 * 44 / 35.07)
        before = self.file.read_bytes()
        fixed = self.check()
        self.assertIsNone(fixed["open"])
        self.assertAlmostEqual(fixed["adj_open"], 36.70 * 44 / 35.07)
        self.assertEqual(fixed["open_check"], oc.SCORE_ONLY)
        self.assertEqual(self.file.read_bytes(), before)
        self.now.return_value = NOW + timedelta(days=1)
        self.assertEqual(oc.verified_bar(self.folder, CODE, DAY, self.orig, None), fixed)
        self.request.assert_called_once_with(DAY)

    def test_plausible_conflict_needs_third_quote_and_proper_batches(self):
        self.yahoo(op=36.90)
        self.orig.update(open=36.90, adj_open=36.90 * 44 / 35.07)
        self.request.return_value = None
        self.pending()
        self.request.assert_called_once_with(DAY)
        self.request.reset_mock()
        self.second.rename(self.second.with_name("092700.txt"))
        self.pending()
        self.request.assert_not_called()

    def test_same_provider_repeated_observation_cannot_replace_missing_quote(self):
        self.yahoo(op=36.70)
        self.orig.update(open=36.70, adj_open=36.70 * 44 / 35.07)
        self.second.write_bytes(tencent("092500"))
        self.pending()
        self.request.assert_not_called()

    def test_repair_cache_and_recheck_on_later_day(self):
        prior = self.file.read_bytes()
        fixed = self.check()
        self.assertEqual(fixed["open"], 36.7)
        self.assertAlmostEqual(fixed["adj_open"], 36.7 * 44 / 35.07)
        self.assertEqual(fixed["open_check"], oc.CORRECTED)
        self.assertEqual(self.file.read_bytes(), prior)
        self.assertEqual(self.orig["open"], 38.54)
        self.now.return_value = NOW + timedelta(days=1)
        later = oc.verified_bar(self.folder, CODE, DAY, self.orig, None)
        self.assertEqual(later, fixed)
        self.request.assert_called_once_with(DAY)

    def test_prior_day_never_fetches(self):
        self.now.return_value = NOW + timedelta(days=1)
        self.pending()
        path = self.cache / "open-check" / DAY / "sina.json"
        path.parent.mkdir(parents=True)
        packet = dict(sina(), captured=self.now.return_value.isoformat())
        path.write_text(json.dumps(packet))
        self.pending()
        self.request.assert_not_called()

    def test_later_split_preserves_historical_price_units(self):
        self.check()
        self.now.return_value = NOW + timedelta(days=1)
        raw = json.loads(self.file.read_bytes())
        item = raw["chart"]["result"][0]
        for values in item["indicators"]["quote"][0].values():
            values[0] /= 2
        item["events"] = dict(splits={"x": dict(date=self.now.return_value.timestamp(),
                                               numerator=2, denominator=1)})
        self.file.write_text(json.dumps(raw))
        self.orig["adj"] /= 2
        result = self.check()
        self.assertEqual(result["open"], 36.7)
        self.assertAlmostEqual(result["adj_open"], 36.7 * 22 / 35.07)
        self.request.assert_called_once()

    def test_two_distinct_agreeing_quotes_required(self):
        self.second.unlink()
        self.pending()
        self.second.write_bytes(tencent("092500"))
        self.pending()
        self.second.write_bytes(tencent("092721", "36.71"))
        self.pending()
        self.request.assert_not_called()

    def test_sina_must_match(self):
        self.request.return_value = None
        self.pending()
        for before, after in [("sz002475", "sz002371"), (DAY, "2026-12-25"),
                              ("15:35:30", "14:59:00"), ("36.700", "36.710"),
                              ("37.060", "37.070"), ("35.070", "35.060"),
                              ("37.020", "37.030"), ("35.010", "35.020")]:
            with self.subTest(field=before):
                packet = sina()
                packet["text"] = packet["text"].replace(before, after)
                self.request.return_value = packet
                self.pending()
                (self.cache / "open-check" / DAY / "sina.json").unlink(missing_ok=True)

    def test_bad_primary_or_corporate_action_not_repaired(self):
        self.yahoo(symbol="002371.SZ")
        self.pending()
        self.yahoo()
        self.orig["div"] = 0.2
        self.pending()
        self.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
