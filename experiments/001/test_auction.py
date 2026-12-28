from datetime import datetime
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest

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
