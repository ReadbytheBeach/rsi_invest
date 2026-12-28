"""Minute clock for the two-month paper experiment. No order-routing interface."""
from datetime import datetime, timedelta
import fcntl
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"experiments/001"))
import fetch
import intraday


def tick(cache, now):
    d = now.date()
    if not intraday.START <= str(d) <= intraday.bj.EXIT:
        return
    if not intraday.active(d):
        return
    if not "0900" <= now.strftime("%H%M") <= "1619":
        return
    prev = cache/"days"/str(d - timedelta(days=1))/"row.json"
    row = json.loads(prev.read_bytes()) if prev.exists() else None
    if row and row["day"] == prev.parent.name:
        intraday.execute(cache, row, now)
    else:
        row = None
    result = intraday.view(cache, row, now)
    fetch.atomic(cache/"intraday.json", json.dumps(result, ensure_ascii=False, allow_nan=False).encode())


def preview(cache, now):
    """只预览下一交易日预案，不执行任何模拟交易。"""
    day = now.date()
    row = json.loads((cache/"days"/str(day)/"row.json").read_bytes())
    if row["day"] != str(day) or now.hour < 17:
        raise ValueError("仅可在当日封账后预览")
    day += timedelta(days=1)
    while str(day) <= intraday.bj.EXIT and not intraday.active(day):
        day += timedelta(days=1)
    if str(day) <= intraday.bj.EXIT:
        result = intraday.view(cache, row, now, preview=day)
        fetch.atomic(cache/"intraday.json", json.dumps(result, ensure_ascii=False, allow_nan=False).encode())


if __name__ == "__main__":
    cache = Path(os.environ["PAPER_CACHE"])
    with (cache/"session.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if sys.argv[1:] == ["--preview"]:
            preview(cache, datetime.now(fetch.CN))
        elif not sys.argv[1:]:
            tick(cache, datetime.now(fetch.CN))
        else:
            raise SystemExit("只支持按当前时钟运行或 --preview")
