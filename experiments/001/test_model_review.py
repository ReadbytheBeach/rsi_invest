"""离线测试公开账本复核。Git 与模型调用均由内存中的合成回执代替。"""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))
try:
    import model_review as review
finally:
    sys.path.pop(0)


DAY = "2027-01-05"
SHA = "a" * 40
CHECKS = dict(assets=True, profit=True, markets=True)
HEADER = "model: gpt-6.3-astra\nreasoning effort: ultra\n"
FIELDS = ("equity", "available", "held", "pending_value", "net_pnl", "realized", "unrealized", "fees")
PRIVATE = "DO-NOT-EXPORT"


def fixture():
    groups = [dict(zip(FIELDS, amounts)) for amounts in (
        (5000001, 4500000, 500001, 0, 1, -2, 3, 569),
        (1499999, 1499999, 0, 0, -1, -1, 0, 115),
        (3500123, 3400000, 0, 100123, 123, 123, 0, 8))]
    account = {k: sum(m[k] for m in groups) for k in FIELDS}

    def amounts(data):
        return dict({k: v / 100 for k, v in data.items()}, notes=PRIVATE, extra_number=123456789)

    portfolio = dict(amounts(account), day=DAY, markets=[amounts(m) for m in groups], trades=[PRIVATE])
    return dict(day=DAY, portfolio=portfolio, remarks=PRIVATE), dict(account=account, groups=groups)


def response(answer=CHECKS, header=HEADER, exit_code=0):
    return subprocess.CompletedProcess(["mock"], exit_code, json.dumps(answer), header + PRIVATE)


class ModelReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.marker = self.cache / "days" / DAY / "published"
        self.marker.parent.mkdir(parents=True)
        self.marker.write_text(SHA + "\n")
        self.record = self.cache / "reviews" / (DAY + ".json")
        self.packet, self.data = fixture()
        for name, value in (("check_output", json.dumps(self.packet).encode()), ("run", response())):
            fake = patch.object(review.subprocess, name, return_value=value)
            setattr(self, name, fake.start())
            self.addCleanup(fake.stop)
        self.output = StringIO()
        capture = redirect_stdout(self.output)
        capture.__enter__()
        self.addCleanup(capture.__exit__, None, None, None)

    def invoke(self, day=DAY):
        return review.review(self.cache, day, Path("mock-cli"))

    def result(self):
        raw = self.record.read_text()
        self.assertNotIn(PRIVATE, raw + self.output.getvalue())
        return json.loads(raw)

    def test_whitelist_cents_and_public_commit(self):
        for sha in (SHA, "b" * 64):
            self.marker.write_text(sha + "\n")
            data = review.published_data(self.cache, DAY)
            self.assertEqual(data, self.data)
            self.assertTrue(all(type(v) is int for m in [data["account"], *data["groups"]] for v in m.values()))
            self.check_output.assert_called_with(
                ["git", "--git-dir", str(self.cache / "publisher.git"), "show", f"{sha}:paper/{DAY}.json"],
                timeout=8, stderr=subprocess.DEVNULL)
        self.assertEqual(review.expected(data), CHECKS)
        self.assertEqual(review.cents(1.15), 115)
        self.assertEqual(review.cents(-0.01), -1)
        for v in (True, "1.20", None, 0.005, float("nan"), float("inf")):
            with self.subTest(v=v), self.assertRaises(ValueError):
                review.cents(v)

    def test_missing_or_invalid_publication_cannot_call_model(self):
        self.marker.unlink()
        self.invoke()
        self.assertFalse(self.record.exists())
        for day in ("2026-12-27", "2027-03-01"):
            marker = self.cache / "days" / day / "published"
            marker.parent.mkdir()
            marker.write_text(SHA)
            self.invoke(day)
        self.marker.write_text("HEAD")
        with self.assertRaises(ValueError):
            self.invoke()
        self.check_output.assert_not_called()
        self.run.assert_not_called()

    def test_bad_packet_rejected_before_model(self):
        p = self.packet["portfolio"]
        for change in (dict(day="2027-01-04"), dict(markets=p["markets"][:2]), dict(fees=1.001)):
            with patch.dict(p, change), self.assertRaises(ValueError):
                self.check_output.return_value = json.dumps(self.packet).encode()
                self.invoke()
        with self.assertRaises(ValueError):
            review.totals(dict(self.packet, day="2027-01-04"), DAY)
        self.run.assert_not_called()
        self.assertFalse(self.record.exists())

    def test_publication_read_error_can_retry_before_first_invocation(self):
        self.check_output.side_effect = subprocess.CalledProcessError(1, ["mock-git"])
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke()
        self.run.assert_not_called()
        self.assertFalse(self.record.exists())
        self.check_output.side_effect = None
        self.assertTrue(self.invoke())
        self.run.assert_called_once()

    def test_existing_running_record_prevents_duplicate_execution(self):
        self.record.parent.mkdir()
        self.record.write_text(json.dumps(dict(status="running", day=DAY)))
        self.invoke()
        self.assertEqual(self.result()["status"], "running")
        self.check_output.assert_not_called()
        self.run.assert_not_called()

    def test_read_only_isolated_cli_and_one_call_per_day(self):
        def inspect(cmd, *, cwd, input, **kwargs):
            self.assertEqual(self.result()["status"], "running")
            self.assertNotEqual(Path(cwd), self.cache)
            self.assertEqual(cmd[0], "mock-cli")
            for flag, value in (("-a", "never"), ("--model", "gpt-6.3-astra"), ("--effort", "ultra"),
                                ("--sandbox", "read-only"), ("--web-search", "disabled")):
                self.assertEqual(cmd[cmd.index(flag) + 1], value)
            for flag in ("--ephemeral", "--ignore-user-config", "--no-read-memories", "--no-subagents"):
                self.assertIn(flag, cmd)
            disabled = {cmd[i+1] for i, flag in enumerate(cmd) if flag == "--disable"}
            self.assertTrue({"apps", "hooks", "plugins", "shell_tool", "unified_exec"} <= disabled)
            path = Path(cmd[cmd.index("--output-schema") + 1])
            self.assertEqual(path.parent, Path(cwd))
            schema = json.loads(path.read_text())
            self.assertFalse(schema["additionalProperties"])
            self.assertEqual(schema["properties"], {k: {"type": "boolean"} for k in CHECKS})
            self.assertEqual(set(schema["required"]), set(CHECKS))
            self.assertEqual(json.loads(input[input.index("{"):]), self.data)
            for forbidden in (PRIVATE, SHA, str(self.cache), "123456789"):
                self.assertNotIn(forbidden, input + str(cmd))
            return response()

        self.run.side_effect = inspect
        self.assertTrue(self.invoke())
        original = self.result()
        self.assertEqual((original["status"], original["checks"], original["agrees"]), ("ok", CHECKS, True))
        self.invoke()
        self.assertEqual(self.result(), original)
        self.check_output.assert_called_once()
        self.run.assert_called_once()
        self.assertFalse(Path(self.run.call_args.kwargs["cwd"]).exists())

    def test_no_execution_evidence_wrong_parameters_or_schema(self):
        for reply in (response(header=""), response(header="model: gpt-6.3-astra\n"),
                      response(header=HEADER.replace("ultra", "high")),
                      response(header=HEADER.replace("astra", "astra-mini")),
                      response(header=HEADER + "model: other\n"),
                      response(header="reasoning effort: high\n" + HEADER),
                      response(header=HEADER * 2),
                      response(exit_code=1), response(dict(CHECKS, extra=True)),
                      response(dict(CHECKS, assets=1)), response({"assets": True}), response([True])):
            self.run.return_value = reply
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                review.audit(self.data, "mock-cli")

    def test_timeout_writes_only_failure_and_does_not_retry(self):
        self.run.side_effect = subprocess.TimeoutExpired(["mock"], 1, output=PRIVATE, stderr=PRIVATE)
        self.assertFalse(self.invoke())
        self.invoke()
        record = self.result()
        self.assertEqual(record["status"], "failed")
        self.assertNotIn("checks", record)
        self.run.assert_called_once()

    def test_malformed_cli_output_not_persisted(self):
        self.run.return_value = subprocess.CompletedProcess(["mock"], 0, PRIVATE, HEADER)
        self.assertFalse(self.invoke())
        record = self.result()
        self.assertEqual(record["status"], "failed")
        self.assertNotIn("checks", record)

    def test_one_cent_discrepancy_in_each_check(self):
        for field, check in (("available", "assets"), ("realized", "profit"), ("fees", "markets")):
            _, data = fixture()
            data["groups"][0][field] += 1
            if check != "markets":
                data["account"][field] += 1
            self.assertEqual(review.expected(data), {**CHECKS, check: False})

    def test_agreed_error_still_needs_attention(self):
        self.packet["portfolio"]["markets"][0]["fees"] += .01
        self.check_output.return_value = json.dumps(self.packet).encode()
        self.run.return_value = response(dict(CHECKS, markets=False))
        self.assertTrue(self.invoke())
        result = self.result()
        self.assertEqual((result["status"], result["agrees"]), ("check", True))

    def test_disagreement_is_separate_from_cli_failure(self):
        self.run.return_value = response(dict(CHECKS, assets=False))
        self.assertTrue(self.invoke())
        result = self.result()
        self.assertEqual((result["status"], result["agrees"]), ("check", False))


if __name__ == "__main__":
    unittest.main()
