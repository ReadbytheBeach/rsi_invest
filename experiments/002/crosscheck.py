"""交叉核对两组的历史开盘价。默认只读本地缓存，汇总不影响主试验。"""

import argparse
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from math import isfinite, prod
from pathlib import Path
import re
import time
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

CN = ZoneInfo("Asia/Shanghai")
PERIODS = (("2024-01-01", "2025-12-31"), ("2026-01-01", "2026-12-25"))
URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param="


def cents(price, volume, factor=1):
    if (
        not price
        or not volume
        or not all(isfinite(float(x)) and float(x) > 0 for x in (price, volume))
    ):
        return None
    return int((Decimal(str(price)) * factor * 100).to_integral_value(ROUND_HALF_UP))


def yahoo(root, code):
    path = root / "prices" / (code + ".json")
    if not path.exists() or not path.with_suffix(".source").exists():
        return {}
    raw = path.read_bytes()
    source = json.loads(path.with_suffix(".source").read_bytes())
    chart = json.loads(raw)["chart"]
    (item,) = chart["result"]
    meta = item["meta"]
    if (
        source["symbol"] != code
        or source["sha256"] != sha256(raw).hexdigest()
        or chart.get("error")
        or meta["symbol"] != code
        or meta["currency"] != "CNY"
        or meta["dataGranularity"] != "1d"
        or meta["exchangeTimezoneName"] != "Asia/Shanghai"
        or meta["instrumentType"] != "EQUITY"
    ):
        raise ValueError(f"{code} 日线来源校验失败")

    def day(t):
        return datetime.fromtimestamp(t, CN).date().isoformat()

    splits = [
        (day(s["date"]), Decimal(str(s["numerator"])) / Decimal(str(s["denominator"])))
        for s in (item.get("events") or {}).get("splits", {}).values()
    ]
    days = list(map(day, item["timestamp"]))
    if days != sorted(set(days)) or any(f <= 0 for _, f in splits):
        raise ValueError(f"{code} 日期或拆股异常")
    (quote,) = item["indicators"]["quote"]
    return {
        d: cents(op, vol, prod(f for when, f in splits if when > d))
        for d, op, vol in zip(days, quote["open"], quote["volume"], strict=True)
    }


def tencent(root, code, start, end, collect):
    symbol = ("sh" if code.endswith(".SS") else "sz") + code[:6]
    path = root / "qq" / f"{symbol}-{start[:4]}.json"
    if path.exists():
        raw = path.read_bytes()
    elif collect and not (code == "600837.SS" and start >= "2025-03-04"):
        time.sleep(0.6)
        url = URL + f"{symbol},day,{start},{end},640,"
        with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as response:
            raw = response.read()
    else:
        return {}
    obj = json.loads(raw)
    rows = obj["data"][symbol]["day"]
    days = [date.fromisoformat(r[0]).isoformat() for r in rows]
    if (
        obj.get("code", 0) != 0
        or not 0 < len(days) < 640
        or days != sorted(set(days))
        or days[0] < start
        or days[-1] > end
    ):
        raise ValueError(f"{symbol} 腾讯日线区间或状态异常")
    result = {d: cents(r[1], r[5]) for d, r in zip(days, rows)}
    if collect and not path.exists():
        path.parent.mkdir(mode=0o700, exist_ok=True)
        with path.open("xb") as f:
            f.write(raw)
    return result


def sina(raw):
    rows = json.loads(raw)
    days = [date.fromisoformat(r["day"]).isoformat() for r in rows]
    start, end = PERIODS[-1]
    if not days or days != sorted(set(days)) or days[0] > start or days[-1] < end:
        raise ValueError("新浪日期顺序或覆盖范围有误")
    return {
        day: cents(r["open"], r["volume"])
        for day, r in zip(days, rows, strict=True)
        if start <= day <= end
    }


def audit_file(root, code, start, supplement):
    symbol = ("sh" if code.endswith(".SS") else "sz") + code[:6]
    path = root / "qq" / f"{symbol}-{start[:4]}.json"
    if supplement and start == PERIODS[-1][0] and not path.exists():
        return root / "sina" / path.name
    return path


def alternate(root, code, start, end, collect, supplement):
    path = audit_file(root, code, start, supplement)
    if path.parent.name == "sina":
        return sina(path.read_bytes()) if path.exists() else {}
    return tencent(root, code, start, end, collect)


def matched_days(root, code, supplement=False):
    """只用于标签过滤。缺少某一端的成交价时，不给出通过标记。"""
    primary = yahoo(root, code)
    result = set()
    for start, end in PERIODS:
        ref = alternate(root, code, start, end, False, supplement)
        result.update(day for day, op in ref.items() if op is not None and primary.get(day) == op)
    return result


def summary(pairs, calendar):
    stocks, dates, counts = Counter(), Counter(), Counter()
    for code, (y, t) in pairs.items():
        for day in sorted(calendar):
            a, b = y.get(day), t.get(day)
            if a is None or b is None:
                counts[
                    "both_missing" if a == b else "yahoo_missing" if a is None else "qq_missing"
                ] += 1
            else:
                counts["paired"] += 1
                if a != b:
                    stocks[code] += 1
                    dates[day] += 1
    return dict(
        days=len(calendar),
        paired=counts["paired"],
        yahoo_missing=counts["yahoo_missing"],
        qq_missing=counts["qq_missing"],
        both_missing=counts["both_missing"],
        differences=stocks.total(),
        by_stock=dict(stocks.most_common()),
        affected_days=len(dates),
        peak_days=dates.most_common(5),
    )


def check(root, collect=False, full=False, supplement=False):
    if collect and supplement:
        raise ValueError("补查只读已固定的缓存")
    groups = json.loads((root / "groups.json").read_bytes())
    size = 100 if full else 5
    sample = {k: groups[k][:size] for k in ("A", "B")}
    codes = sample["A"] + sample["B"]
    if len(set(codes)) != 2 * size or not all(re.fullmatch(r"[0-9]{6}\.(SS|SZ)", s) for s in codes):
        raise ValueError("抽查名单错误")
    prices = {s: yahoo(root, s) for s in codes}
    out = {
        "sample": sample,
        "reference": "tencent_plus_sina" if supplement else "tencent",
        "note": "日历取样本双源日期并集。缺失按单边和双边分列，含无量或停牌。"
        "仅核对同日开盘到分，差异按股票及前五个集中日计数。两端可能共享上游，不能验证实际成交。",
    }
    for start, end in PERIODS:
        pairs = {s: (prices[s], alternate(root, s, start, end, collect, supplement)) for s in codes}
        days = {
            d for pair in pairs.values() for values in pair for d in values if start <= d <= end
        }
        out[start[:4]] = {
            k: summary({s: pairs[s] for s in subset}, days)
            for k, subset in {**sample, "all": codes}.items()
        }
    return out


def aggregate(report):
    public = {"sample_size": {k: len(v) for k, v in report["sample"].items()}}
    for field in ("note", "reference"):
        public[field] = report[field]
    for start, _ in PERIODS:
        period = public[start[:4]] = {}
        for key, row in report[start[:4]].items():
            values = dict(row)
            values["affected_stocks"] = len(values.pop("by_stock"))
            values["reference_missing"] = values.pop("qq_missing")
            period[key] = values
    return public


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--full", action="store_true", help="核对全部 200 只，默认只看每组前五只")
    parser.add_argument("--collect", action="store_true", help="逐份获取尚未缓存的腾讯日线")
    parser.add_argument(
        "--supplement", action="store_true", help="只对缺整份对照的 2026 年样本使用新浪"
    )
    parser.add_argument("--aggregate", action="store_true", help="仅输出分组计数")
    args = parser.parse_args()
    result = check(args.cache, args.collect, args.full, args.supplement)
    print(json.dumps(aggregate(result) if args.aggregate else result, ensure_ascii=False, indent=2))
