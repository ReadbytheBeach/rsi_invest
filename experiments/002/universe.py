"""从事前披露的 ETF 名单确定两批试验股票和一批保留股票，不使用收益或数据可得性。"""

import argparse
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.error import HTTPError

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "001"))
import fetch  # noqa: E402

URL = "https://pdf.dfcfw.com/pdf/H2_AN202308311596891462_1.pdf"
PDF_HASH = "d151fca837ce8abb2fbe17f5b9186519d0784b214e6b4fe990ed8024590029b9"
LIST_HASH = "8fc6e89956ee389507274020a263df599894193c972591b218a22269845ef918"
START, END = date(2023, 12, 1), date(2026, 12, 25)


def digest(data):
    return sha256(data).hexdigest()


def parse_report(pdf):
    if digest(pdf.read_bytes()) != PDF_HASH:
        raise ValueError("中报版本不同，先人工核对来源")
    text = subprocess.check_output(["pdftotext", "-layout", str(pdf), "-"], encoding="utf8")
    section = text.rsplit(
        "7.3.1   期末指数投资按公允价值占基金资产净值比例大小排序的所有股票投资明细", 1
    )[-1].split("7.3.2", 1)[0]
    records = re.findall(r"^\s*(\d{1,3})\s+(\d{6})\s+", section, re.M)
    if [int(rank) for rank, _ in records] != list(range(1, 301)):
        raise ValueError("持仓序号有缺漏")
    symbols = [code + (".SS" if code.startswith("6") else ".SZ") for _, code in records]
    if digest(("\n".join(symbols) + "\n").encode()) != LIST_HASH:
        raise ValueError("代码列表与原始提取不符")
    return symbols


def split(symbols):
    if len(symbols) != 300 or len(set(symbols)) != 300:
        raise ValueError("名单必须是 300 只不重复股票")
    candidates = sorted(
        set(symbols) - set(fetch.STOCKS), key=lambda s: digest(("rsi-invest-002|" + s).encode())
    )
    if len(candidates) != 293:
        raise ValueError("与实验 001 的重合数不符")
    return {"A": candidates[:100], "B": candidates[100:200], "reserve": candidates[200:]}


def collect(cache):
    groups = split(parse_report(cache / "source.pdf"))
    manifest = cache / "groups.json"
    if manifest.exists() and json.loads(manifest.read_bytes()) != groups:
        raise ValueError("已固定的分组有变化")
    if not manifest.exists():
        fetch.atomic(manifest, json.dumps(groups, indent=2).encode())
    folder = cache / "prices"
    folder.mkdir(mode=0o700, exist_ok=True)
    for i, code in enumerate(groups["A"] + groups["B"], 1):
        path = folder / (code + ".json")
        meta = folder / (code + ".source")
        if path.exists() and meta.exists():
            if digest(path.read_bytes()) != json.loads(meta.read_bytes())["sha256"]:
                raise ValueError("缓存校验不通过")
            continue
        try:
            data, info = fetch.download(code, START, END)
            fetch.atomic(path, data)
            fetch.atomic(meta, json.dumps(info, sort_keys=True).encode())
            print(i, code, info["rows"], info["first"], info["last"], flush=True)
        except HTTPError as exc:
            print(i, code, "HTTP", exc.code, flush=True)
            if exc.code in (401, 403, 429):
                break
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(i, code, type(exc).__name__, flush=True)
        time.sleep(0.6)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path, help="含中报 source.pdf 的本地目录")
    parser.add_argument("--collect", action="store_true", help="仅下载 A、B 两组日线")
    args = parser.parse_args()
    assignments = split(parse_report(args.cache / "source.pdf"))
    print({name: len(codes) for name, codes in assignments.items()})
    if args.collect:
        collect(args.cache)
