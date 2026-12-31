"""仅为 2026 年缺少整份腾讯对照的股票补查新浪公开日线。"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import time
from urllib.request import Request, urlopen

import crosscheck

URL = "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"


def missing(root):
    groups = json.loads((root / "groups.json").read_bytes())
    for code in groups["A"] + groups["B"]:
        symbol = ("sh" if code.endswith(".SS") else "sz") + code[:6]
        if (root / "prices" / (code + ".source")).exists() and not (
            root / "qq" / (symbol + "-2026.json")
        ).exists():
            yield symbol


def collect(root):
    symbols = list(missing(root))
    batch = sha256(("\n".join(symbols) + "\n").encode()).hexdigest()
    if batch != "239f6beddc3f28d0cb94acdb2859c5772d07f5e35e6b3fa6640892e18366066b":
        raise ValueError("本次缺失名单与原补查批次不同，不能混用")
    folder = root / "sina"
    folder.mkdir(mode=0o700, exist_ok=True)
    for i, symbol in enumerate(symbols, 1):
        path = folder / (symbol + "-2026.json")
        if path.exists():
            crosscheck.sina(path.read_bytes())
            continue
        time.sleep(1.2)
        url = f"{URL}?symbol={symbol}&scale=240&ma=no&datalen=260"
        with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as response:
            raw = response.read()
        values = crosscheck.sina(raw)
        with path.open("xb") as f:
            f.write(raw)
        print(i, symbol, len(values), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--collect", action="store_true")
    args = parser.parse_args()
    print("待补查", len(list(missing(args.cache))), flush=True)
    if args.collect:
        collect(args.cache)
