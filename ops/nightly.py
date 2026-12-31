"""Build an immutable daily packet on the host, publish only explicit public outputs."""
import argparse
from copy import deepcopy
from datetime import date, datetime, timedelta
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"experiments/001"))
sys.path.append(str(ROOT/"experiments/004"))
import brief
import daily
import fetch

CACHE = Path(os.environ["PAPER_CACHE"])
REMOTE = "git@github.com:ReadbytheBeach/rsi_invest.git"
SHADOW_UNAVAILABLE = "实验 003 的影子评价暂不可用。本次未据此调整模拟交易。"
PRIVATE_MARKERS = (b"/home/", b"/tmp/", b"PRIVATE KEY", b"github_pat_", b"ghp_", b".codex/")


def git(*args, data=None, directory=None, env=None):
    return subprocess.run(["git", *args], input=data, stdout=subprocess.PIPE, check=True,
                          timeout=90, cwd=directory or CACHE/"publisher.git", env=env).stdout


def files(day, weekly):
    names = [f"reports/{day}.md", f"reports/{day}.svg", "reports/latest.md",
             f"strategies/{day}.md", f"paper/{day}.json"]
    if day >= daily.START:
        names.extend([f"reports/{day}-allocation.svg", f"paper/trades/{day}.csv", f"reports/{day}.pptx"])
    if weekly:
        names.append("reports/weekly/" + date.fromisoformat(day).strftime("%G-W%V") + ".md")
    return names


def publish(row, folder):
    day = row["day"]
    names = files(day, row["weekly"])
    repo = CACHE/"publisher.git"
    if not repo.exists():
        git("init", "--bare", "--object-format=sha256", str(repo), directory=CACHE)
    git("fetch", "--no-tags", REMOTE, "refs/heads/main")
    parent = git("rev-parse", "FETCH_HEAD").strip().decode()
    existing = git("ls-tree", "--name-only", parent, "--", *names).decode().splitlines()
    for name in existing:
        if name.startswith("reports/weekly/") or name == "reports/latest.md":
            continue
        if git("show", parent + ":" + name) != (folder/name).read_bytes():
            raise RuntimeError("Different record already published: " + name)
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp)/"index"),
                   GIT_AUTHOR_NAME="RSI Invest", GIT_COMMITTER_NAME="RSI Invest",
                   GIT_AUTHOR_EMAIL="research@users.noreply.github.com",
                   GIT_COMMITTER_EMAIL="research@users.noreply.github.com")
        git("read-tree", parent, env=env)
        for name in names:
            p = folder/name
            if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(folder.resolve()):
                raise ValueError("Unsafe report file")
            payload = p.read_bytes()
            if name.endswith(".pptx"):
                brief.verify(payload)
            elif any(key in payload for key in PRIVATE_MARKERS):
                raise ValueError("Private field detected")
            blob = git("hash-object", "-w", "--stdin", data=payload, env=env).strip().decode()
            git("update-index", "--add", "--cacheinfo", "100644", blob, name, env=env)
        tree = git("write-tree", env=env).strip().decode()
        if tree == git("rev-parse", parent+"^{tree}").strip().decode():
            return parent
        sha = git("commit-tree", tree, "-p", parent, "-m", f"{day} 模拟交易与策略复盘", env=env).strip().decode()
        git("push", REMOTE, sha + ":refs/heads/main", env=env)
        git("fetch", "--no-tags", REMOTE, "refs/heads/main")
        for name in names:
            if git("show", "FETCH_HEAD:" + name) != (folder/name).read_bytes():
                raise ValueError("Remote verification failed")
        return sha


def due(now):
    if now.hour < 18 or (now.hour == 18 and now.minute < 45):
        return str(min(now.date() - timedelta(days=1), date.fromisoformat(daily.END)))
    return str(min(now.date(), date.fromisoformat(daily.END)))


def add_review(row, history, folder, *, latest=True):
    # 交易已封存。摘要单独保存，发布重试不重复推理，失败时仍照常出账。
    path = folder/"review.json"
    try:
        import rag
        import rag_build
        if not path.exists():
            with tempfile.TemporaryDirectory(dir=CACHE) as td:
                index = (CACHE if latest else Path(td))/rag.INDEX
                result = rag_build.review(index, history + [row], row["day"])
            daily.write(path, json.dumps(result, ensure_ascii=False, allow_nan=False))
        review = json.loads(path.read_bytes())
        rag.markdown(review)
        row["rag"] = review
    except Exception as error:
        print("RAG unavailable:", type(error).__name__, file=sys.stderr)


def shadow_note(row, history, folder):
    """评价只接收封存数据的副本，报告只接收摘要。"""
    path = folder / "shadow003.json"
    try:
        import shadow003
        sealed = path.exists()
        result = (json.loads(path.read_bytes()) if sealed
                  else shadow003.review(deepcopy(history + [row])))
        if result["day"] != row["day"] or row["day"] != folder.name or result["version"] != "003.1":
            raise ValueError("影子评价日期或版本不符")
        if not sealed and history and history[-1]["day"] >= "2026-12-31":
            previous = folder.parent / history[-1]["day"] / "shadow003.json"
            if previous.is_file():
                old = json.loads(previous.read_bytes())
                if old["day"] != history[-1]["day"] or old["version"] != result["version"]:
                    raise ValueError("前次复验记录不匹配")
                check = shadow003.review(deepcopy(history))
                result["revised"] = old["inputs_sha256"] != check["inputs_sha256"]
        note = shadow003.markdown(result)
        if not note.strip() or any(key in note.encode() for key in PRIVATE_MARKERS):
            raise ValueError("影子评价摘要不可用")
        if not sealed:
            daily.write(path, json.dumps(result, ensure_ascii=False, allow_nan=False))
        return note
    except Exception as error:
        print("Shadow 003 unavailable:", type(error).__name__, file=sys.stderr)
        return SHADOW_UNAVAILABLE


def watch_note(day):
    """日终可选观察，只读独立定时器产物，无网络和交易依赖。"""
    try:
        import watch004
        note = watch004.note(CACHE, day)
        if any(key in note.encode() for key in PRIVATE_MARKERS):
            raise ValueError("观察摘要不可用")
        return note
    except Exception as error:
        print("Watch 004 unavailable:", type(error).__name__, file=sys.stderr)
        return "扩大观察范围的资料暂不可用。模拟账本照常核算。"


def execute(day, mode, now, prepare_only=False):
    days = CACHE / "days"
    folder = days / day
    if not daily.ZERO <= day <= daily.END or (folder/"published").exists():
        return
    # 重试只推送已完成的同一份报告，避免覆盖新日的本机状态或再次调用模型。
    if (folder/"prepared").exists():
        if not prepare_only and (day < str(now.date()) or now.hour >= 19):
            deliver(json.loads((folder/"row.json").read_bytes()), folder)
        return
    history = []
    latest = True
    for p in sorted(days.glob("????-??-??/row.json")):
        if p.parent.name > day:
            latest = False
        if p.parent.name < day:
            history.append(json.loads(p.read_bytes()))
    if not history and day != daily.ZERO:
        raise ValueError("Seed missing")
    if (folder/"row.json").exists():
        row = json.loads((folder/"row.json").read_bytes())
    else:
        row = daily.collect(day, CACHE, history, offline=(mode == "seed"))
        if day == daily.ZERO:
            assert row["state"]["equity"] == 100000 and row["state"]["trade_count"] == 0
        if day != daily.ZERO and (day != str(now.date()) or now.hour < 17):
            raise ValueError("No retroactive signals")
        if day >= daily.START:
            try:
                import rag_paper
                row["quote_gaps"] = rag_paper.quote_gaps(CACHE/"observations"/"hk", day)
                if row["quote_gaps"]:
                    stages = {}
                    for item in row["quote_gaps"]:
                        stages.setdefault(rag_paper.STAGES[item["stage"]], []).append(item["code"])
                    issues = "。".join(k + " " + "、".join(v) for k, v in stages.items())
                    row["details"] += "\n\n**港股通行情证据缺口**　" + issues + "。缺少快照不推断为停牌。"
            except Exception as error:
                print("Quote coverage unavailable:", type(error).__name__, file=sys.stderr)
        folder.mkdir(exist_ok=True, parents=True)
        daily.write(folder/"row.json", json.dumps(row, ensure_ascii=False, allow_nan=False))
    shadow = shadow_note(row, history, folder) if mode != "seed" and day >= "2026-12-31" else ""
    if day >= daily.START:
        add_review(row, history, folder, latest=latest)
    if mode != "seed" and day >= "2026-12-31":
        shadow = "\n\n".join(filter(None, (shadow, watch_note(day))))
    live = daily.render(row, history, folder, shadow_note=shadow)
    if latest:
        daily.write(CACHE/"live.json", json.dumps(live, ensure_ascii=False, allow_nan=False))
        if row.get("intraday") and history and day == str(now.date()):
            import intraday
            try:
                snapshot = intraday.view(CACHE, history[-1], now, final=row)
                daily.write(CACHE/"intraday.json", json.dumps(snapshot, ensure_ascii=False, allow_nan=False))
            except (KeyError, ValueError, TypeError, OSError) as err:
                print("Intraday display unavailable:", type(err).__name__, file=sys.stderr)
    if mode == "seed":
        for name in files(day, row["weekly"]):
            daily.write(ROOT/name, (folder/name).read_text())
        return
    daily.write(folder/"prepared", day+"\n")
    if not prepare_only and (day < str(now.date()) or now.hour >= 19):
        deliver(row, folder)


def deliver(row, folder):
    day = row["day"]
    sha = publish(row, folder)
    daily.write(folder/"published", sha+"\n")
    print("Verified", day, sha)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["seed","scheduled"])
    args = parser.parse_args()
    now = datetime.now(fetch.CN)
    with (CACHE/"lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.mode == "seed":
            execute(daily.ZERO, args.mode, now)
            return
        day = due(now)
        # 先封存当日记录。旧报告上传失败也不会错过今天的取数窗口。
        current = day >= daily.START and ((CACHE/"days"/day/"row.json").exists() or day == str(now.date()))
        if current:
            execute(day, args.mode, now, prepare_only=True)
        for p in sorted((CACHE/"days").glob("????-??-??/row.json")):
            if p.parent.name < day and not (p.parent/"published").exists():
                execute(p.parent.name, args.mode, now)
        if current:
            execute(day, args.mode, now)


if __name__ == "__main__":
    main()
