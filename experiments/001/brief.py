"""Deterministic PowerPoint renderer and pre-publication checks for the paper account."""
import io
import json
from pathlib import Path
import subprocess
import sys
from xml.etree import ElementTree
from zipfile import ZipFile

import fetch
import ledger
import portfolio

ROOT = Path(__file__).resolve().parents[2]


def verify(payload):
    with ZipFile(io.BytesIO(payload)) as z:
        if any(i.file_size > 1_000_000 for i in z.infolist()) or len(z.infolist()) > 120:
            raise ValueError("简报文件异常")
        slides = [n for n in z.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")]
        if len(slides) != 3 or z.testzip():
            raise ValueError("简报页数或校验错误")
        for name in z.namelist():
            content = z.read(name)
            if (name.endswith((".bin",".vba")) or any(t in content for t in (
                    b"/home/", b"/tmp/", b"PRIVATE KEY", b"ghp_", b"github_pat_", b".codex/",
                    b'TargetMode="External"', b"file://"))):
                raise ValueError("简报含外部对象或非公开内容")
            if name.endswith((".xml", ".rels")):
                ElementTree.fromstring(content)


def export(data, path):
    python = ROOT/".venv/bin/python"
    args = [str(python) if python.exists() else sys.executable,"-B",str(ROOT/"ops/briefing.py")]
    payload = subprocess.run(args, input=json.dumps(data, allow_nan=False).encode(), stdout=subprocess.PIPE,
                             timeout=40, check=True).stdout
    verify(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_bytes() == payload:
        return
    fetch.atomic(path,payload)


def opening():
    seed = json.loads((ROOT/"paper/2026-12-27.json").read_bytes())
    snapshot = json.loads((ROOT/"reports/2026-12-28-preopen.json").read_bytes())
    leaders = []
    for key in portfolio.MARKETS:
        scores = portfolio.ranking(seed,key)
        code = max(scores,key=scores.get)
        leaders.append([portfolio.STOCKS[code],scores[code]])
    order = json.loads((ROOT/"experiments/001/first_orders.json").read_bytes())["main"]
    trade = ledger._trade(None,order["code"],"buy",order["qty"],order["limit"],order["day"])
    return dict(portfolio=snapshot,opening=True,leaders=leaders,order=order,budget=trade["gross"]+trade["fees"])


if __name__ == "__main__":
    export(opening(), ROOT/"reports/2026-12-28-preopen.pptx")
