from collections import Counter
from pathlib import Path
import unittest
from unittest.mock import patch

import rag_replay as rag

HERE = Path(__file__).resolve().parent


class ReplayDocumentsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = rag.replay_documents(HERE)

    def test_corpus_and_provenance(self):
        self.assertEqual(Counter(d["kind"] for d in self.docs), {"forecast": 3980, "replay": 182})
        self.assertEqual(len(set(d["id"] for d in self.docs)), len(self.docs))
        self.assertEqual(sum(d["prob"] is None for d in self.docs), 12)
        lines = {name: (HERE / name).read_text().splitlines()
                 for name in ("equity.csv", "trades.csv", "predictions.csv")}
        for d in self.docs:
            self.assertLess(d["day"], d["available"])
            self.assertEqual("up" in d, d["kind"] == "forecast")
            self.assertEqual("pnl" in d, d["kind"] == "replay")
            self.assertEqual("rate" in d, d["kind"] == "replay")
            for source in d["sources"]:
                path, line = source.split("#L")
                self.assertEqual(str(Path(path).parent), "experiments/001")
                record = lines[Path(path).name][int(line) - 1]
                if not path.endswith("equity.csv"):
                    self.assertIn(d["code"], record)

    def test_direction_and_trade_are_independent(self):
        pair = {d["kind"]: d for d in self.docs if d["code"] == "002475.SZ" and d["day"] == "2024-11-20"}
        self.assertEqual(pair["forecast"]["up"], 1)
        self.assertEqual(pair["forecast"]["available"], "2024-11-22")
        self.assertEqual(pair["replay"]["available"], "2024-11-25")
        self.assertEqual(pair["replay"]["pnl"], -465.28)
        self.assertEqual(pair["forecast"]["prob"], pair["replay"]["prob"])

    def setUp(self):
        self.rows = {name: list(rag._rows(HERE, name))[:n] for name, n in
                     (("trades.csv", 2), ("equity.csv", 3), ("predictions.csv", 9))}

    def documents(self):
        with patch.object(rag, "_rows", side_effect=lambda folder, name: self.rows[name]):
            return rag.replay_documents(HERE)

    def test_fees_counted_once_and_no_invented_probability(self):
        self.rows["predictions.csv"] = []
        trade, = self.documents()
        self.assertEqual(trade["pnl"], 342.33)
        self.assertAlmostEqual(trade["rate"], 342.33 / 19437.73)
        self.assertIsNone(trade["prob"])
        self.rows["trades.csv"].pop()
        self.assertEqual(self.documents(), [])

    def test_ambiguous_pairs_and_corporate_actions(self):
        buy, sell = self.rows["trades.csv"]
        entry, exit_day = self.rows["equity.csv"][1:]
        for row, change in [(buy, {"source": "auction"}), (buy, {"fees": "31.46"}),
                            (sell, {"qty": "1200"}), (sell, {"code": "002475.SZ"}),
                            (entry, {"notes": "股份倍数 1.1"}), (exit_day, {"notes": "派息"}),
                            (entry, {"cash": "80000"}), (exit_day, {"cumulative_fees": "40"})]:
            with patch.dict(row, change):
                self.assertFalse(any(d["kind"] == "replay" for d in self.documents()))

    def test_duplicate_prediction_is_not_used(self):
        pred = next(d for d in self.rows["predictions.csv"] if d["symbol"] == "601088.SS")
        self.rows["predictions.csv"].append(pred)
        selected = [d for d in self.documents() if d["code"] == "601088.SS"]
        self.assertEqual([d["kind"] for d in selected], ["replay"])
        self.assertIsNone(selected[0]["prob"])


if __name__ == "__main__":
    unittest.main()
