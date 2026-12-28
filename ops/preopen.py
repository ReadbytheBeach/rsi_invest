"""Reproduce the opening snapshot only, from the 2026-12-27 seed and archived Dec 25 closes."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "experiments/001"))
import allocation
import book
import fetch
import portfolio
import run


def build(cache):
    row = json.loads((ROOT/"paper/2026-12-27.json").read_bytes())
    (ds, closes, *_), _ = run.load(cache/"paper", daily=True)
    if str(ds[-1]) != row["main"]["day"]:
        raise ValueError("仅接受期初原始行情")
    models = json.loads((book.HERE/"results.json").read_bytes())["frozen_graph"]
    row["sensitivity"] = portfolio.sensitivity(str(ds[-1]), row["signals"], closes, models)
    snapshot, _ = portfolio.build(row, [], opening=True)
    snapshot["sensitivity"] = row["sensitivity"]
    return snapshot


def publish_local(snapshot, folder):
    folder.mkdir(parents=True, exist_ok=True)
    stem = snapshot["day"] + "-preopen"
    name = stem + ".svg"
    text = (f"# {snapshot['day']} · 首日盘前快照\n\n"
            "三市场合计 100,000 元虚拟本金，交易与费用均从零开始。"
            "盘前数据来自 [期初记录](../paper/2026-12-27.json)和[封存预案](../experiments/001/first_orders.json)。"
            "此页保留开盘前的判断，盘后请看[最新日报](latest.md)。\n\n"
            + portfolio.markdown(snapshot, name)
            + f"\n[资金与模型检验数据]({stem}.json) · [生成脚本](../ops/preopen.py) · [交流图记](../journal/README.md#每天如何复核一笔交易)\n")
    for suffix, data in [(".json", json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False)+"\n"),
                         (".svg", allocation.render(snapshot)), (".md", text)]:
        dest = folder / (stem + suffix)
        if dest.exists() and dest.read_bytes() != data.encode():
            raise ValueError("不能覆盖不同的盘前记录")
        if not dest.exists():
            fetch.atomic(dest, data.encode())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT/"reports")
    args = parser.parse_args()
    publish_local(build(args.cache), args.output)
