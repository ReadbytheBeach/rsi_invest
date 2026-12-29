from datetime import datetime
from http.client import RemoteDisconnected
from io import BytesIO
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import auction
from fetch import CN


def sample(stamp="20261228092501", price="47.61", name="立讯精密"):
    a = [""]*49
    a[1:7] = [name,"002475",price,"47.06",price,"5678"]
    a[30],a[47],a[48]=stamp,"51.77","42.35"
    return ('v_sz002475="'+"~".join(a)+'";').encode("gb18030")


class OpeningEvidence(unittest.TestCase):
    def test_evidence_window(self):
        when = datetime(2026,12,28,9,26,tzinfo=CN)
        self.assertEqual(auction.parse(sample(),when)["002475.SZ"]["open"],47.61)
        for raw in (sample("20261225092501"),sample("20261228092459"),
                    sample("20261228093001"),sample(price="0"),sample(name="XD立讯精密")):
            self.assertFalse(auction.parse(raw,when))
        self.assertFalse(auction.parse(sample(),when.replace(hour=10)))

    def test_disagreement(self):
        with TemporaryDirectory() as t:
            folder=Path(t)/"auction"/"2026-12-28"
            folder.mkdir(parents=True)
            (folder/"092601.txt").write_bytes(sample())
            self.assertIn("002475.SZ",auction.read(Path(t),folder.name))
            (folder/"092802.txt").write_bytes(sample(price="47.62"))
            self.assertFalse(auction.read(Path(t),folder.name))


class Capture(unittest.TestCase):
    def setUp(self):
        self.cache = Path(self.enterContext(TemporaryDirectory()))
        self.folder = self.cache / "auction" / "2026-12-28"
        self.now = datetime(2026, 12, 28, 9, 26, tzinfo=CN)
        self.clock = self.enterContext(patch("auction.datetime", wraps=datetime)).now
        self.clock.return_value = self.now
        self.request = self.enterContext(patch("auction.urlopen"))
        self.sleep = self.enterContext(patch("time.sleep"))

    def test_short_disconnect_recovers(self):
        self.request.side_effect = [RemoteDisconnected(), BytesIO(sample())]
        auction.capture(self.cache, self.now)
        self.assertEqual([c.kwargs["timeout"] for c in self.request.call_args_list], [4, 4])
        self.sleep.assert_called_once_with(1)
        self.assertEqual((self.folder / "092600.txt").read_bytes(), sample())

    def test_empty_responses_stop_after_two_attempts(self):
        self.request.side_effect = [BytesIO(b" \n"), BytesIO()]
        self.clock.return_value = self.now.replace(minute=28)
        auction.capture(self.cache, self.clock.return_value)
        self.assertEqual(self.request.call_count, 2)
        self.assertFalse(list(self.folder.glob("*")))

    def test_no_retry_after_minute_boundary(self):
        self.request.side_effect = RemoteDisconnected()
        self.sleep.side_effect = lambda _: setattr(self.clock, "return_value", self.now.replace(minute=27))
        auction.capture(self.cache, self.now)
        self.request.assert_called_once()
        self.assertFalse(list(self.folder.glob("*")))

    def test_response_in_next_minute_is_discarded(self):
        def delayed(*args, **kwargs):
            self.clock.return_value = self.now.replace(minute=29)
            return BytesIO(sample())
        self.request.side_effect = delayed
        self.clock.return_value = self.now.replace(minute=28)
        auction.capture(self.cache, self.clock.return_value)
        self.request.assert_called_once()
        self.assertFalse(list(self.folder.glob("*")))

    def test_no_retry_on_denial_or_bad_quote(self):
        self.request.side_effect = [HTTPError(auction.URL, 403, "Denied", {}, None),
                                    BytesIO(sample(price="0"))]
        with self.assertRaises(HTTPError):
            auction.capture(self.cache, self.now)
        auction.capture(self.cache, self.now)
        self.sleep.assert_not_called()
        self.assertFalse(auction.read(self.cache, self.folder.name))

    def test_already_sealed_minute(self):
        self.folder.mkdir(parents=True)
        path = self.folder / "092600.txt"
        path.write_bytes(sample())
        self.clock.return_value = self.now.replace(second=1)
        auction.capture(self.cache, self.clock.return_value)
        self.request.assert_not_called()
        self.assertEqual(path.read_bytes(), sample())
