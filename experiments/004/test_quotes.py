"""完全合成的双来源收盘核验与私有缓存测试。"""

from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import quotes


NOW = datetime.fromisoformat("2026-12-31T17:30:00+08:00")
CODE = "002475.SZ"


def row(source, code=CODE, name="立讯精密", stamp="20261231150300", **changes):
    tag = ("sz" if code.endswith("SZ") else "sh") + code[:6]
    a = [""] * 62
    if source == "qq":
        prefix, sep = "v_", "~"
        a[:7] = ["51" if tag.startswith("sz") else "1", name, code[:6], "11.23", "99", "10", "12"]
        a[30], a[33], a[34], a[61] = stamp, "12.5", "9", "GP-A"
    else:
        prefix, sep = "var hq_str_", ","
        a[:6] = [name, "10.000", "17", "11.230", "12.500", "9.000"]
        dt = datetime.strptime(stamp, "%Y%m%d%H%M%S")
        a[8], a[30], a[31], a[32] = "1200", str(dt.date()), str(dt.time()), "00"
    for k, v in changes.items():
        a[int(k[1:])] = v
    return (prefix + tag + '="' + sep.join(a) + '";\n').encode("gb18030")


class Quotes(unittest.TestCase):
    def check(self, qq=None, sina=None, now=NOW):
        return quotes.compare(
            [CODE], row("qq") if qq is None else qq, row("sina") if sina is None else sina, now
        )

    def test_price_columns_time_zone_and_midday_diagnostics(self):
        self.assertEqual(
            self.check(now=NOW.astimezone(timezone.utc))["bars"][CODE], [1000, 1250, 900, 1123]
        )
        raw = row("qq", stamp="20261231101001")
        self.assertEqual(
            quotes.decode_rows("qq", raw, [CODE])[CODE]["ohlc"], [1000, 1250, 900, 1123]
        )
        for stamp in ("20261230153000", "20261231145959", "20261231173001"):
            self.assertEqual(self.check(qq=row("qq", stamp=stamp))["missing"], [CODE])
            self.assertEqual(self.check(sina=row("sina", stamp=stamp))["missing"], [CODE])

    def test_invalid_identity_shape_and_risk(self):
        for raw in (
            b"",
            row("qq", f0="1"),
            row("qq", f2="002476"),
            row("qq", f33="10.5"),
            row("qq", f34="NaN"),
            row("qq") * 2,
            row("qq", name=""),
        ):
            self.assertEqual(self.check(qq=raw)["missing"], [CODE])
        self.assertEqual(
            self.check(sina=row("sina").replace(b"sz002475", b"sh002475"))["missing"], [CODE]
        )
        for raw in (
            row("sina", name="*ST样本"),
            row("sina", name="退市样本"),
            row("sina", f32="01"),
            row("sina", f8="0"),
        ):
            self.assertEqual(self.check(sina=raw)["excluded"], [CODE])
        self.assertEqual(self.check(qq=row("qq", f6="0"))["excluded"], [CODE])
        with self.assertRaises(ValueError):
            quotes.compare(["920185.BJ"], b"", b"", NOW)

    def test_name_or_any_cent_conflict(self):
        for field in ("f1", "f3", "f4", "f5", "name"):
            value = {"f1": "10.01", "f3": "11.24", "f4": "12.51", "f5": "9.01", "name": "另一只"}[
                field
            ]
            self.assertEqual(self.check(sina=row("sina", **{field: value}))["conflicts"], [CODE])

    def test_four_disjoint_outcomes_and_nonzero_range(self):
        codes = [CODE, "600028.SS", "600600.SS", "600585.SS"]
        a = (
            row("qq")
            + row("qq", codes[2], f3="11.22")
            + row("qq", codes[3], f33="10", f34="10", f3="10")
        )
        b = b"".join(row("sina", s) for s in codes)
        result = quotes.compare(codes, a, b, NOW)
        self.assertEqual(
            result,
            dict(
                bars={CODE: [1000, 1250, 900, 1123]},
                missing=codes[1:2],
                conflicts=codes[2:3],
                excluded=codes[3:],
            ),
        )

    def test_redirect_cannot_claim_known_origin(self):
        with TemporaryDirectory() as tmp, patch.object(quotes, "urlopen") as request:
            request.return_value.__enter__.return_value.geturl.return_value = (
                "https://example.invalid/"
            )
            path = Path(tmp)
            self.assertEqual(quotes.collect(path, [CODE], NOW)["missing"], [CODE])
            self.assertFalse(list(path.iterdir()))

    def test_collection_cache_and_no_premarket_calls(self):
        with TemporaryDirectory() as tmp, patch.object(quotes, "urlopen") as request:
            path = Path(tmp) / "day"
            for hour in (9, 14):
                self.assertEqual(
                    quotes.collect(path, [CODE], NOW.replace(hour=hour))["missing"], [CODE]
                )
            request.assert_not_called()
            self.assertFalse(path.exists())

            def answer(req, timeout):
                self.assertTrue(0 < timeout <= 10)
                response = BytesIO(row("qq" if "gtimg" in req.full_url else "sina"))
                response.geturl = lambda: req.full_url
                return response

            request.side_effect = answer
            result = quotes.collect(path, [CODE], NOW)
            self.assertEqual(result, self.check())
            self.assertEqual(quotes.collect(path, [CODE], NOW + timedelta(minutes=1)), result)
            self.assertEqual(request.call_count, 2)
            saved = next(path.glob("*.raw"))
            saved.write_bytes(b"tampered")
            self.assertEqual(quotes.collect(path, [CODE], NOW)["missing"], [CODE])
            self.assertEqual(request.call_count, 2)

    def test_denial_stops_only_one_source(self):
        codes = [f"600{i:03}.SS" for i in range(105)]
        seen = []

        def answer(req, timeout):
            url = req.full_url
            seen.append(url)
            if "gtimg" in url:
                raise HTTPError(url, 403, "denied", {}, None)
            response = BytesIO(
                b"".join(row("sina", t[2:] + ".SS") for t in url.split("=")[1].split(","))
            )
            response.geturl = lambda: url
            return response

        with TemporaryDirectory() as tmp, patch.object(quotes, "urlopen", side_effect=answer):
            result = quotes.collect(Path(tmp), codes, NOW)
        self.assertEqual(result["missing"], codes)
        self.assertEqual(len(seen), 4)
        self.assertEqual(sum("gtimg" in url for url in seen), 1)
        self.assertTrue(40 <= len(seen[0].split(",")) <= 50)


if __name__ == "__main__":
    unittest.main()
