"""把脱敏的元能力变更记录渲染成独立 HTML，不访问网络或交易账户。"""

import argparse
from datetime import date, datetime
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
SOURCE = "events.json"
TEMPLATE = "template.html"
MARK = "@@ATLAS_JSON@@"
FIELDS = {"id", "status", "title", "question", "method", "evidence", "limit", "sources"}
PRIVATE = re.compile(
    r"/home/|/tmp/|\.codex/|PRIVATE KEY|github_pat_|ghp_|Bearer |@|127\.0\.0\.1|192\.168\.|https?://",
    re.I,
)


def today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def clean(text):
    require(
        isinstance(text, str) and text.strip() == text and text and not PRIVATE.search(text),
        "内容为空、有首尾空白或包含不应发布的地址、个人信息或凭证",
    )


def validate(events, through):
    require(isinstance(events, list) and events, "需要至少一条变更")
    state = {}
    previous = date.min
    for event in events:
        require(
            isinstance(event, dict) and set(event) == {"day", "note", "items"}, "变更字段不完整"
        )
        day = date.fromisoformat(event["day"])
        require(
            day.isoformat() == event["day"] and previous <= day <= through,
            "日期必须按北京时间递增，不能使用未来日期",
        )
        previous = day
        clean(event["note"])
        require(isinstance(event["items"], list) and event["items"], "需要关联至少一项能力")
        seen = set()
        for patch in event["items"]:
            require(isinstance(patch, dict) and set(patch) <= FIELDS, "未知字段")
            key = patch.get("id", "")
            require(
                isinstance(key, str)
                and re.fullmatch(r"[0-9]{2,4}", key)
                and key == f"{int(key):02d}"
                and int(key)
                and key not in seen,
                "编号无效或在同一条变更内重复",
            )
            seen.add(key)
            item = state.get(key, {}) | patch
            require(
                set(item) == FIELDS and item["status"] in ("live", "tested", "open"),
                f"{key} 新增时需完整定义，且标明状态",
            )
            for field in FIELDS - {"sources"}:
                clean(item[field])
            require(isinstance(item["sources"], list) and item["sources"], "缺少依据")
            for link in item["sources"]:
                require(isinstance(link, dict) and set(link) == {"label", "path"}, "引用格式错误")
                clean(link["label"])
                clean(link["path"])
                file = link["path"].split("#")[0]
                require(
                    re.fullmatch(r"[\w./-]+", file)
                    and not file.startswith(("/", "."))
                    and all(p not in ("", ".", "..") for p in file.split("/")),
                    "必须使用仓库内相对路径",
                )
            state[key] = item
    return state


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def write(path, text):
    require(not path.is_symlink(), f"拒绝写入符号链接 {path.name}")
    if path.exists() and path.read_text() == text:
        return
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        f.write(text)
    os.chmod(f.name, 0o644)
    os.replace(f.name, path)


def archived(path):
    if not path.exists():
        return []
    data = re.search(
        r'<script id="events" type="application/json">(.*?)</script>', path.read_text(), re.S
    )
    require(data is not None, "已有文件格式不符，保留原件")
    return json.loads(data[1])


def versions(events):
    """有变化的日期递增主版本，当天追加记录递增修订号。"""
    result = []
    day, edition, revision = None, 0, 0
    for event in events:
        if day != event["day"]:
            day, edition, revision = event["day"], edition + 1, 0
        else:
            revision += 1
        result.append(f"v{edition}.{revision}")
    return result


def snapshot(day, version):
    return f"投资元能力图谱-{day}-{version}.html"


def build(folder, events, now, check=False):
    validate(events, now)
    template = (folder / TEMPLATE).read_text()
    require(template.count(MARK) == 1, "页面模板缺少唯一的数据位置")
    latest = folder / "index.html"
    previous = archived(latest)
    require(previous == events[: len(previous)], "请追加更正，不要改写历史记录")
    if previous:
        require(
            all(r["day"] == now.isoformat() for r in events[len(previous) :]),
            "新变更请使用北京时间当天日期",
        )
    tags = versions(events)
    pages = {}
    rename = None
    # 根目录只放当前版本。换日时把前一日的原文件归档，同日只改修订号。
    current = folder.parent / snapshot(events[-1]["day"], tags[-1])
    if previous and len(previous) < len(events):
        day = previous[-1]["day"]
        prior = folder.parent / snapshot(day, tags[len(previous) - 1])
        target = current if day == events[-1]["day"] else folder / prior.name
        require(
            prior.is_file()
            and not prior.is_symlink()
            and prior.read_bytes() == latest.read_bytes()
            and not target.exists()
            and not target.is_symlink()
            and not current.exists()
            and not current.is_symlink(),
            "旧版缺失或图谱文件有额外修改，保留原件",
        )
        rename = prior, target
    for i, event in enumerate(events, 1):
        day = event["day"]
        if i < len(events) and events[i]["day"] == day:
            continue
        path = current if i == len(events) else folder / snapshot(day, tags[i - 1])
        if rename and path == rename[1] and path != current:
            pages[path] = rename[0].read_text()
            continue
        group = events[:i]
        old = archived(path)
        if old:
            require(old == group[: len(old)], f"{day} 历史快照与变更记录冲突")
            if day < now.isoformat():
                require(group == old, "历史已归档，请在今天追加更正")
                if i == len(events):
                    pages[latest] = path.read_text()
                continue
        pages[path] = (
            template.replace("@@VERSION@@", tags[i - 1])
            .replace("@@DAY@@", day)
            .replace("@@VERSIONS@@", ",".join(tags[:i]))
            .replace(MARK, encode(group))
        )
        if i == len(events):
            pages[latest] = pages[path]
    if rename and not check:
        rename[0].rename(rename[1])
    for path, text in pages.items():
        if check:
            require(path.exists() and path.read_text() == text, f"{path.name} 需要生成")
        else:
            write(path, text)
    return list(pages)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True)


def stage(events, now):
    """仅在提交总图数据时运行，不把部分暂存的输入或手工改动带入本次提交。"""
    for name in (SOURCE, TEMPLATE, "build.py"):
        require(
            git("show", ":atlas/" + name) == (ROOT / name).read_text(),
            "请先完整暂存总图的输入和程序",
        )
    old = []
    if "events.json" in git("ls-tree", "--name-only", "HEAD", "--", SOURCE).splitlines():
        old = json.loads(git("show", "HEAD:atlas/" + SOURCE))
        require(old == events[: len(old)], "变更记录只可追加")
        require(
            all(r["day"] == now.isoformat() for r in events[len(old) :]),
            "新变更请使用北京时间当天日期",
        )
    pages = build(ROOT, events, now)
    names = {os.path.relpath(p, ROOT) for p in pages}
    if old and len(old) < len(events):
        day = old[-1]["day"]
        prior = snapshot(day, versions(old)[-1])
        if git("ls-files", "--", "../" + prior):
            require(not (ROOT.parent / prior).exists(), "上次的根目录版本仍存在，请核对归档")
            names.add("../" + prior)
        if day != events[-1]["day"]:
            # 常规命令可能已在提交前移动了文件。归档必须与上次发布的图完全一致。
            require(
                (ROOT / prior).read_text() == git("show", "HEAD:" + prior),
                "归档与此前的根目录版本不一致",
            )
            names.add(prior)
    git("add", "--", *names)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="核对现有快照，不写文件")
    mode.add_argument("--stage", action="store_true", help="供本仓库提交钩子使用")
    mode.add_argument("--note", help="追加一条今天的脱敏变化或领悟")
    p.add_argument("--items", help='JSON 数组，示例 [{"id":"07"}]。调整时仅需增加变化字段')
    args = p.parse_args()
    if (args.items is None) != (args.note is None):
        p.error("--note 和 --items 必须一起提供")
    now = today()
    source = ROOT / SOURCE
    events = json.loads(source.read_text())
    if args.note is not None:
        new = dict(day=now.isoformat(), note=args.note, items=json.loads(args.items))
        if new not in events:
            events.append(new)
    validate(events, now)
    if args.stage:
        stage(events, now)
    else:
        build(ROOT, events, now, args.check)
        if args.note is not None:
            write(source, json.dumps(events, ensure_ascii=False, indent=2) + "\n")
    print(
        "投资元能力图谱", versions(events)[-1], "·", events[-1]["day"], "·", len(events), "条记录"
    )


if __name__ == "__main__":
    main()
