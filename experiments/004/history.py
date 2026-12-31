"""只读实验 002 的双来源缓存。生成私有日线输入或在相同输入上复验。"""

import argparse
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import json
from math import prod
from pathlib import Path
from statistics import mean
import sys
from zoneinfo import ZoneInfo

import numpy as np
import screen

CN = ZoneInfo("Asia/Shanghai")
RANGES = {"2024-25": ("2024-01-01", "2025-12-31"), "2026": ("2026-01-01", "2026-12-25")}


def prepare(cache, anchors, audit=None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "002"))
    import crosscheck as cc
    import transfer as tr

    groups = json.loads((cache / "groups.json").read_bytes())
    tr.validate_groups(groups)
    if sorted(set(groups["A"] + groups["B"]) - {"600837.SS"}) != screen.CODES:
        raise ValueError("名单不符")
    manifest = json.loads((anchors / "sources.json").read_bytes())
    sessions = set()
    for s in tr.run.STOCKS:
        raw = (anchors / (s + ".json")).read_bytes()
        if sha256(raw).hexdigest() != manifest[s + ".json"]["sha256"]:
            raise ValueError("日历来源不符")
        sessions.update(str(d) for d in tr.series(raw, s)[0] if str(d) >= "2024")
    if max(sessions) != RANGES["2026"][1]:
        raise ValueError("日历截止日有误")
    data = {d: {} for d in sorted(sessions)}

    quality = {
        k: dict(
            available=sum(a <= d <= b for d in data) * len(screen.CODES),
            conflict=0,
            invalid=0,
            matched=0,
        )
        for k, (a, b) in RANGES.items()
    }

    def day(t):
        return datetime.fromtimestamp(t, CN).date().isoformat()

    for code in screen.CODES:
        primary = cc.yahoo(cache, code)
        raw = (cache / "prices" / (code + ".json")).read_bytes()
        (item,) = json.loads(raw)["chart"]["result"]
        (q,) = item["indicators"]["quote"]
        splits = [
            (day(e["date"]), Decimal(str(e["numerator"])) / Decimal(str(e["denominator"])))
            for e in item.get("events", {}).get("splits", {}).values()
        ]
        refs = {}
        for start, end in cc.PERIODS:
            ops = cc.alternate(cache, code, start, end, False, True)
            path = cc.audit_file(cache, code, start, True)
            rows = json.loads(path.read_bytes())
            if path.parent.name == "qq":
                for r in rows["data"][path.name.split("-")[0]]["day"]:
                    refs[r[0]] = [ops[r[0]]] + [cc.cents(r[i], r[5]) for i in (3, 4, 2)]
            else:
                for r in rows:
                    if r["day"] in ops:
                        refs[r["day"]] = [ops[r["day"]]] + [
                            cc.cents(r[k], r["volume"]) for k in ("high", "low", "close")
                        ]
        for i, stamp in enumerate(item["timestamp"]):
            d = day(stamp)
            if d not in data or d not in refs or not primary.get(d):
                continue
            factor = prod(ratio for when, ratio in splits if when > d)
            bar = [primary[d]] + [
                cc.cents(q[k][i], q["volume"][i], factor) for k in ("high", "low", "close")
            ]
            stats = quality["2026" if d.startswith("2026-") else "2024-25"]
            if None in bar or None in refs[d]:
                continue
            if bar != refs[d]:
                stats["conflict"] += 1
            elif not screen.valid(bar):
                stats["invalid"] += 1
            else:
                stats["matched"] += 1
                data[d][code] = bar
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    if audit is not None:
        for stats in quality.values():
            stats["missing"] = (
                stats["available"] - stats["matched"] - stats["conflict"] - stats["invalid"]
            )
        audit.update(data_sha256=sha256(raw).hexdigest(), periods=quality)
    return raw


def evaluate(data):
    plans = [screen.select(bars) for bars in data]
    daily = np.full(len(data) - 1, np.nan)
    scored = []
    unique = set()
    for i, plan in enumerate(plans[:-1]):
        unique.update(p["code"] for p in plan["picks"])
        diffs = screen.score(plan, data[i + 1])
        if diffs:
            daily[i] = mean(diffs.values())
            scored.extend(diffs.values())
    if np.isfinite(daily).sum() < 20:
        raise ValueError("可评分日期太少")
    rng = np.random.default_rng(1231)
    size = len(daily)
    starts = rng.integers(0, size - 19, size=(2000, (size + 19) // 20))
    idx = (starts[:, :, None] + np.arange(20)).reshape(2000, -1)[:, :size]
    lo, hi = np.nanquantile(np.nanmean(daily[idx], axis=1), [0.025, 0.975])
    return dict(
        possible=size,
        days=int(np.isfinite(daily).sum()),
        insufficient=sum(p["valid"] < screen.MINIMUM for p in plans[:-1]),
        no_pick=sum(not p["picks"] and p["valid"] >= screen.MINIMUM for p in plans[:-1]),
        selected=sum(len(p["picks"]) for p in plans[:-1]),
        unique=len(unique),
        scored=len(scored),
        positive=int((daily > 0).sum()),
        delta=float(np.nanmean(daily)),
        lo=float(lo),
        hi=float(hi),
    )


def report(raw):
    days = json.loads(raw)
    if list(days) != sorted(days):
        raise ValueError("日期乱序")
    periods = {
        label: evaluate([bars for d, bars in days.items() if left <= d <= right])
        for label, (left, right) in RANGES.items()
    }
    return dict(
        version=screen.VERSION,
        pool_sha256=screen.PIN,
        data_sha256=sha256(raw).hexdigest(),
        periods=periods,
        consistent=all(p["lo"] > 0 for p in periods.values()),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--prepare", nargs=2, type=Path, metavar=("CACHE", "ANCHORS"))
    args = parser.parse_args()
    if args.prepare:
        audit = {}
        raw = prepare(*args.prepare, audit=audit)
        with args.dataset.open("xb") as f:
            f.write(raw)
        print(json.dumps(audit, indent=2))
    else:
        print(
            json.dumps(
                report(args.dataset.read_bytes()), ensure_ascii=False, indent=2, allow_nan=False
            )
        )
