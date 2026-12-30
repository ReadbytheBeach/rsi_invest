"""用虚构的变更、页面和隔离的 Git 仓库验证总图生成流程。"""

from datetime import date, timedelta
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import build


TEMPLATE = '<title>初版 @@VERSION@@ · @@DAY@@</title><script id="events" type="application/json">@@ATLAS_JSON@@</script>'
DAY = date(2020, 5, 6)


def item(key="01"):
    return dict(
        id=key,
        title="观察样本",
        question="记录是否完整？",
        status="open",
        method="逐项核对。",
        evidence="仅有示例。",
        limit="需要更多样本。",
        sources=[dict(label="依据", path="README.md")],
    )


def event(day, *items, note="新增记录"):
    return dict(day=day.isoformat(), note=note, items=list(items))


class AtlasTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.folder = self.repo / "atlas"
        self.folder.mkdir()
        (self.repo / "README.md").write_text("示例\n")
        self.template = self.folder / "template.html"
        self.template.write_text(TEMPLATE)
        self.source = self.folder / "events.json"
        self.latest = self.folder / "index.html"
        self.first = event(DAY, item())

    def test_same_day_merge_then_change_status_and_template(self):
        log = [self.first]
        build.build(self.folder, log, DAY)
        initial = self.repo / f"投资元能力图谱-{DAY}-v1.0.html"
        self.assertIn(f"初版 v1.0 · {DAY}", initial.read_text())
        log.append(event(DAY, dict(id="01", status="tested"), item("02")))
        build.build(self.folder, log, DAY)
        self.assertFalse(initial.exists())
        first = self.repo / f"投资元能力图谱-{DAY}-v1.1.html"
        self.assertIn(f"初版 v1.1 · {DAY}", first.read_text())
        old = first.read_bytes()
        self.assertEqual(build.archived(first), log)
        self.assertEqual(self.latest.read_bytes(), old)
        later = DAY + timedelta(days=2)
        self.template.write_text(TEMPLATE.replace("初版", "新版"))
        log.append(event(later, dict(id="01", status="live", evidence="完成复核。")))
        build.build(self.folder, log, later)
        self.assertFalse(first.exists())
        self.assertEqual((self.folder / first.name).read_bytes(), old)
        self.assertEqual(
            {p.name for p in self.folder.glob("*.html")},
            {first.name, "index.html", "template.html"},
        )
        current = self.repo / f"投资元能力图谱-{later}-v2.0.html"
        self.assertEqual(list(self.repo.glob("*.html")), [current])
        self.assertEqual(self.latest.read_bytes(), current.read_bytes())
        self.assertIn(f"新版 v2.0 · {later}", self.latest.read_text())
        self.assertEqual(build.archived(self.latest), log)
        state = build.validate(log, later)
        self.assertEqual(state["01"], dict(item(), status="live", evidence="完成复核。"))
        self.assertEqual(state["02"], item("02"))

    def test_same_day_rename_preserves_unrelated_edits(self):
        log = [self.first]
        build.build(self.folder, log, DAY)
        prior = self.repo / f"投资元能力图谱-{DAY}-v1.0.html"
        target = self.repo / f"投资元能力图谱-{DAY}-v1.1.html"
        log.append(event(DAY, dict(id="01"), note="第二条"))
        with self.assertRaises(ValueError):
            build.build(self.folder, log, DAY, check=True)
        self.assertTrue(prior.is_file())
        self.assertFalse(target.exists())
        for file in (prior, target):
            file.write_text("未归档的编辑")
            with self.assertRaises(ValueError):
                build.build(self.folder, log, DAY)
            self.assertEqual(file.read_text(), "未归档的编辑")
            self.assertEqual(build.archived(self.latest), [self.first])
            prior.write_bytes(self.latest.read_bytes())

    def test_no_changes_no_rewrites_and_check_is_read_only(self):
        log = [self.first]
        build.build(self.folder, log, DAY)
        days = (DAY, DAY + timedelta(days=1))
        pages = [self.latest, self.repo / f"投资元能力图谱-{DAY}-v1.0.html"]
        for p in pages:
            os.utime(p, (1000, 1000))
        for d in days:
            build.build(self.folder, log, d)
            build.build(self.folder, log, d, check=True)
        self.assertEqual([p.stat().st_mtime for p in pages], [1000, 1000])
        self.latest.unlink()
        with self.assertRaises(ValueError):
            build.build(self.folder, log, DAY, check=True)
        self.assertFalse(self.latest.exists())

    def test_reject_rewrite_removal_backdating_and_invalid_input(self):
        now = DAY + timedelta(days=2)
        log = [self.first, event(DAY, dict(id="01", status="tested"))]
        build.build(self.folder, log, DAY)
        before = {p: p.read_bytes() for p in self.repo.rglob("*.html")}
        for bad in (
            [dict(self.first, note="覆盖原结论"), log[1]],
            log[:-1],
            log + [event(DAY, item("03"))],
            log + [event(DAY + timedelta(days=1), item("03"))],
            log + [event(now + timedelta(days=1), item("03"))],
            log + [event(now, item(), item())],
            log + [event(now, dict(id="99", title="缺少其他字段"))],
            log + [event(now, dict(id="01", status="unknown"))],
            log + [event(now, dict(id="01", sources=[dict(label="无效", path="../README.md")]))],
            log + [event(now, item(), note="name@example.invalid")],
        ):
            with self.subTest(log=bad), self.assertRaises(ValueError):
                build.build(self.folder, bad, now)
        self.assertEqual({p: p.read_bytes() for p in self.repo.rglob("*.html")}, before)

    def test_embedded_text_cannot_close_the_data_element(self):
        log = [event(DAY, item(), note="文本含 </script> 结束标记")]
        build.build(self.folder, log, DAY)
        self.assertEqual(self.latest.read_text().count("</script>"), 1)
        self.assertEqual(build.archived(self.latest), log)

    def test_cli_repeated_note_written_once(self):
        shutil.copyfile(Path(build.__file__), self.folder / "build.py")
        today = build.today()
        self.source.write_text(json.dumps([event(today, item())]))
        args = [
            sys.executable,
            "-B",
            "build.py",
            "--note",
            "补充观察",
            "--items",
            json.dumps([dict(id="01", status="tested")]),
        ]
        for _ in range(2):
            subprocess.run(args, cwd=self.folder, capture_output=True, check=True)
        log = json.loads(self.source.read_text())
        self.assertEqual(len(log), 2)
        self.assertEqual(log[1]["note"], "补充观察")
        self.assertEqual(build.archived(self.latest), log)

    def test_commit_generates_pages_in_same_commit_and_rejects_backfill(self):
        # 不继承真实 Git 仓库的索引、钩子、用户身份或全局设置。
        env = dict(
            PATH=os.environ["PATH"],
            HOME=str(self.repo),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
        )

        def git(*args, succeeds=True):
            result = subprocess.run(
                [
                    "git",
                    "-c",
                    "core.quotePath=false",
                    "-c",
                    "user.name=Example",
                    "-c",
                    "user.email=example@example.invalid",
                    *args,
                ],
                cwd=self.repo,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode == 0, succeeds, result.stderr)
            return result.stdout.strip()

        git("init", "--template=")
        git("add", "README.md")
        git("commit", "-m", "placeholder")
        shutil.copyfile(Path(build.__file__), self.folder / "build.py")
        hook = self.repo / ".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        shutil.copyfile(Path(build.__file__).with_name("pre-commit"), hook)
        hook.chmod(0o755)
        today = build.today()
        log = [event(today - timedelta(days=2), item())]
        self.source.write_text(json.dumps(log))
        git("add", "atlas/build.py", "atlas/template.html", "atlas/events.json")
        git("commit", "-m", "first")
        first = git("rev-parse", "HEAD")
        prior = f"投资元能力图谱-{log[0]['day']}-v1.0.html"
        original_blob = git("rev-parse", f"HEAD:{prior}")
        current = f"投资元能力图谱-{today}-v2.0.html"
        self.source.write_text(json.dumps(log + [event(today - timedelta(days=1), item("02"))]))
        git("add", "atlas/events.json")
        git("commit", "-m", "backdate", succeeds=False)
        self.assertEqual(git("rev-parse", "HEAD"), first)
        log.append(event(today, dict(id="01", status="live")))
        self.source.write_text(json.dumps(log))
        git("add", "atlas/events.json")
        self.source.write_text(json.dumps(log + [event(today, item("02"))]))
        git("commit", "-m", "partial", succeeds=False)
        self.assertEqual(git("rev-parse", "HEAD"), first)
        self.source.write_text(json.dumps(log))
        git("commit", "-m", "append")
        self.assertEqual(git("rev-parse", "HEAD^"), first)
        self.assertEqual(
            set(git("diff", "--no-renames", "--name-only", "HEAD^", "HEAD").splitlines()),
            {"atlas/events.json", "atlas/index.html", prior, f"atlas/{prior}", current},
        )
        self.assertEqual(git("rev-parse", f"HEAD:atlas/{prior}"), original_blob)
        self.assertEqual(
            git("show", f"HEAD:{current}"),
            git("show", "HEAD:atlas/index.html"),
        )
        self.assertEqual(build.archived(self.latest), log)
        log.append(event(today, dict(id="01"), note="补充限制"))
        self.source.write_text(json.dumps(log))
        git("add", "atlas/events.json")
        git("commit", "-m", "same day revision")
        revised = f"投资元能力图谱-{today}-v2.1.html"
        files = git("ls-tree", "--name-only", "-r", "HEAD").splitlines()
        self.assertEqual(
            {path for path in files if "投资元能力图谱-" in path}, {f"atlas/{prior}", revised}
        )
        self.assertEqual(
            set(git("diff", "--no-renames", "--name-only", "HEAD^", "HEAD").splitlines()),
            {"atlas/events.json", "atlas/index.html", current, revised},
        )
        self.assertEqual(git("rev-parse", f"HEAD:atlas/{prior}"), original_blob)
        self.assertEqual(git("show", f"HEAD:{revised}"), git("show", "HEAD:atlas/index.html"))
        self.assertEqual(git("status", "--porcelain"), "")

    def test_version_sequence(self):
        log = [self.first] + [event(DAY, dict(id="01"), note=f"观察 {n}") for n in range(10)]
        self.assertEqual(build.versions(log)[-2:], ["v1.9", "v1.10"])
        self.assertEqual(build.versions(log + [event(DAY + timedelta(days=8), item())])[-1], "v2.0")


if __name__ == "__main__":
    unittest.main()
