"""只读模拟盘终端。关闭窗口、暂停刷新或失去连接均不影响交易时钟。"""
import argparse
from datetime import datetime
import fcntl
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import select
import shutil
import subprocess
import sys
import termios
import time
import tty

import model_review as review
from terminal_view import render

CACHE = Path.home()/".local/state/rsi-invest"
TITLE = "RSI Invest · 模拟交易"
TASKS = {"intraday": "交易时钟", "capture": "行情采集", "daily": "盘后核账"}
FIELDS = "Id,ActiveState,NextElapseUSecRealtime,LastTriggerUSec,ExecMainExitTimestamp,Result"


def read(path):
    try:
        value = json.loads(path.read_bytes())
        return value if isinstance(value, dict) else {}
    except (ValueError, OSError):
        return {}


def short(value):
    match = re.search(r"\d{4}-(\d\d-\d\d \d\d:\d\d:\d\d)", value or "")
    return match[1] if match else "—"


def parse_timers(output):
    units = {}
    for block in output.strip().split("\n\n"):
        props = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        units[props.get("Id")] = props
    timers = []
    for task, label in TASKS.items():
        unit = "rsi-invest-" + task
        timer, job = units.get(unit+".timer", {}), units.get(unit+".service", {})
        last = job.get("ExecMainExitTimestamp") or timer.get("LastTriggerUSec")
        if job.get("ActiveState") in ("active", "activating"):
            result = "执行中"
        elif job.get("Result") != "success":
            result = "失败" if job else "待核验"
        else:
            result = "正常" if last else "未运行"
        timers.append(dict(label=label, active=timer.get("ActiveState") == "active",
                           next=short(timer.get("NextElapseUSecRealtime")), last=short(last), result=result))
    return timers


def clock_status():
    names = ["rsi-invest-"+k+"."+kind for k in TASKS for kind in ("timer", "service")]
    try:
        report = subprocess.check_output(
            ["systemctl", "--user", "show", *names, "--property="+FIELDS], timeout=2,
            env=dict(os.environ, LC_ALL="C", TZ="Asia/Shanghai"), text=True, stderr=subprocess.DEVNULL)
        return parse_timers(report)
    except (OSError, subprocess.SubprocessError):
        return []


def machines():
    # 仅复用本机监控页已采集的两台机器读数，不发起远程探测。
    conn = HTTPConnection("127.0.0.1", 8799, timeout=1)
    try:
        conn.request("GET", "/metrics.json")
        response = conn.getresponse()
        if response.status == 200:
            nodes = json.loads(response.read(65536))["nodes"]
            return [n for n in nodes if isinstance(n, dict)]
    except (OSError, HTTPException, TypeError, ValueError, KeyError):
        pass
    finally:
        conn.close()
    return []


def model_status(record, day, now):
    state = dict(name=review.LABEL, effort=review.EFFORT, at="—", verified=False,
                 status="等待复核", note="等待当日公开账本与独立复核结果。")
    if not record:
        return state
    state.update(status="本次未完成", note="尚未核实模型执行结果。")
    if (record.get("day"), record.get("model"), record.get("effort")) != (day, review.MODEL, review.EFFORT):
        return state
    try:
        stamp = datetime.fromisoformat(record["time"])
        if stamp.tzinfo is None or stamp > now or str(stamp.astimezone(review.CN).date()) != day:
            return state
    except (KeyError, ValueError, TypeError):
        return state
    state["at"] = stamp.astimezone(review.CN).strftime("%m-%d %H:%M:%S")
    status, checks = record.get("status"), record.get("checks")
    if status == "running" and (now-stamp).total_seconds() < 210:
        state.update(status="复核中", note="仅核对已发布的模拟账户汇总。")
    elif (status in ("ok", "check") and isinstance(checks, dict)
          and set(checks) == set(review.CHECKS) and all(type(x) is bool for x in checks.values())
          and type(record.get("agrees")) is bool):
        clean = record["agrees"] and all(checks.values())
        if clean == (status == "ok"):
            state.update(status="复核完成" if clean else "需检查差异", verified=True,
                         note="资金、净盈亏与三个市场分项均核对一致。" if clean else "账面或复核结果存在差异。")
    return state


def snapshot(cache, now):
    timers, nodes = clock_status(), machines()
    live, intraday = read(cache/"live.json"), read(cache/"intraday.json")
    day = str(now.date())
    published = "—"
    for marker in sorted((cache/"days").glob("????-??-??/published"), reverse=True):
        if marker.parent.name <= day and marker.is_file():
            day = marker.parent.name
            published = datetime.fromtimestamp(marker.stat().st_mtime, review.CN).strftime("%F %T")
            break
    model = model_status(read(cache/"reviews"/(day+".json")), day, now)
    warnings = []
    if not timers:
        warnings.append("定时器状态不可用")
    for timer in timers:
        if not timer["active"] or timer["result"] in ("失败", "待核验"):
            warnings.append(timer["label"]+"异常")
    if not live or not intraday:
        warnings.append("本机快照不完整")
    if model["status"] in ("需检查差异", "本次未完成"):
        warnings.append("模型"+model["status"])
    return dict(timers=timers, nodes=nodes, intraday=intraday, live=live, model=model,
                published=published, alarm="  ".join(warnings), now=now.strftime("%F %T"))


def screen(lock):
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    fd = sys.stdin.fileno()
    attrs = termios.tcgetattr(fd)
    previous, refresh = [], 0
    try:
        tty.setcbreak(fd)
        print(f"\033]0;{TITLE}\007\033[?1049h\033[?25l", end="", flush=True)
        while True:
            if time.monotonic() >= refresh:
                state = snapshot(CACHE, datetime.now(review.CN))
                refresh = time.monotonic()+5
            state["now"] = datetime.now(review.CN).strftime("%F %T")
            size = shutil.get_terminal_size()
            lines = render(state, size.columns, size.lines).splitlines()
            for i in range(min(size.lines, max(len(previous), len(lines)))):
                line = lines[i] if i < len(lines) else ""
                if i >= len(previous) or previous[i] != line:
                    print(f"\033[{i+1};1H{line}\033[K", end="")
            sys.stdout.flush()
            previous = lines
            if select.select([fd], [], [], 1)[0] and os.read(fd, 1) in (b"", b"q", b"Q", b"\x04"):
                break
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, attrs)
        print("\033[0m\033[?25h\033[?1049l", end="", flush=True)


def scheduled(now):
    if not "0859" <= now.strftime("%H%M") <= "1619":
        return False
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"experiments/001"))
    import intraday
    return intraday.active(now.date())


def launch(mode):
    if mode == "--once":
        print(render(snapshot(CACHE, datetime.now(review.CN)), 112, 32, color=False))
        return
    if mode == "--scheduled" and not scheduled(datetime.now(review.CN)):
        return
    with (CACHE/"terminal.lock").open("a") as lock:
        try:
            if mode == "--screen":
                screen(lock)
                return
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if mode != "--screen" and shutil.which("xdotool"):
                subprocess.run(["xdotool", "search", "--name", "^"+TITLE+"$", "windowactivate"], timeout=5)
            return
    subprocess.run(["gnome-terminal", "--window", "--hide-menubar", "--geometry=112x32",
                    "--title="+TITLE, "--zoom=1.15", "--", "/usr/bin/python3", "-B",
                    str(Path(__file__).resolve()), "--screen"], check=True, timeout=12)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    for action in ("--show", "--scheduled", "--once", "--screen"):
        group.add_argument(action, dest="mode", action="store_const", const=action)
    try:
        launch(parser.parse_args().mode or "--show")
    except KeyboardInterrupt:
        pass
