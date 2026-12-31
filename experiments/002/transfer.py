"""跨股票、跨时段验证。只读本地快照及原有模型，不训练也不连接模拟盘。"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np
import crosscheck
from universe import START, END, HERE, digest

sys.path.insert(0, str(HERE.parent / "001"))
import run  # noqa: E402

PIN = "c4427dae5b801e2ac69a362b99e519fd27fd9bbf6519c8c2099ebc72b25c7098"
GROUPS = {
    "A": "e12df3a1cedde6bd7b675fe4d116874e4c837afdbc125097698cc277a52f0609",
    "B": "f217c9a76052a7840a2540779ff07c431e5a023243d1b64a62e2e9e90a0f91cd",
    "reserve": "02ca61c9824ef68cec9cea15730039604dc2cbd63cc24709ece2c0ff0143c788",
}
PERIODS = {"2024-25": ("2024-01-01", "2025-12-31"), "2026": ("2026-01-01", str(END))}


def validate_groups(groups):
    used = set(run.STOCKS)
    for key, expected in GROUPS.items():
        symbols = groups[key]
        if digest(("\n".join(symbols) + "\n").encode()) != expected or used.intersection(symbols):
            raise ValueError(f"{key} 名单变化或样本重合")
        used.update(symbols)


def load_models():
    raw = (HERE.parent / "001" / "results.json").read_bytes()
    if digest(raw) != PIN:
        raise ValueError("实验 001 模型已变更")
    frozen = json.loads(raw)
    pairs = []
    for code in run.STOCKS:
        own, graph = (frozen[name][code] for name in ("frozen_own", "frozen_graph"))
        if own["inputs"] != [code] or graph["inputs"] != [code] + run.PARENTS[code]:
            raise ValueError("特征顺序变化")
        if run.PARENTS[code]:
            pairs.append((own, graph))
        elif own != graph:
            raise ValueError("无上游时模型不一致")
    return pairs


def series(raw, code):
    dates, close, op = run.parse(raw, code, str(END))
    (item,) = json.loads(raw)["chart"]["result"]
    (q,) = item["indicators"]["quote"]
    low, high, raw_open, raw_close = (
        np.asarray(q[k], dtype=float) for k in ("low", "high", "open", "close")
    )
    if any(arr.shape != dates.shape for arr in (low, high, raw_open, raw_close)):
        raise ValueError("日线长度不匹配")
    valid = (low > 0) & np.isfinite(high) & (low <= raw_close) & (raw_close <= high)
    close[~valid] = np.nan
    op[~(valid & (low <= raw_open) & (raw_open <= high))] = np.nan
    keep = dates >= np.datetime64(START)
    return dates[keep], close[keep], op[keep]


def align(calendar, source):
    dates, close, op = source
    idx = np.searchsorted(calendar, dates)
    if np.any(idx >= len(calendar)) or not np.array_equal(calendar[idx], dates):
        raise ValueError("快照含日历外日期")
    out = np.full((2, len(calendar)), np.nan)
    out[:, idx] = close, op
    return out


def forecast(pairs, close, upstream):
    """只使用截至 T 的收盘序列。任一模板缺输入时，配对预测共同缺失。"""
    features = run.changes(close)
    own, graph = [], []
    for base, linked in pairs:
        x = np.column_stack([features] + [upstream[s] for s in linked["inputs"][1:]])
        own.append(run.predict(base, features))
        graph.append(run.predict(linked, x))
    # 取固定七对的等权平均，不能在缺失日改用子集。
    return np.mean(own, axis=0), np.mean(graph, axis=0)


def observations(pairs, close, op, upstream):
    own, graph = forecast(pairs, close, upstream)
    entry, exit_ = op[4:-1], op[5:]
    label = np.where(np.isfinite(entry) & np.isfinite(exit_), exit_ > entry, np.nan)
    return np.column_stack((own[:-2], graph[:-2], label))


def interval(daily):
    """整日一起抽样。移动区块保留相邻日之间的相关性。"""
    block = 20
    length = len(daily)
    if length < block or not np.isfinite(daily).any():
        raise ValueError("有效评分日过少")
    rng = np.random.default_rng(1231)
    starts = rng.integers(0, length - block + 1, (2000, (length + block - 1) // block))
    idx = (starts[:, :, None] + np.arange(block)).reshape(2000, -1)[:, :length]
    return np.nanquantile(np.nanmean(daily[idx], axis=1), [0.025, 0.975])


def avg(values, mask, axis):
    count = mask.sum(axis=axis)
    total = np.where(mask, values, 0.0).sum(axis=axis)
    return np.divide(total, count, where=count > 0, out=np.full(total.shape, np.nan))


def metrics(obs):
    # 形状为股票、信号日、字段。各指标共用配对掩码。
    own, graph, y = np.moveaxis(obs, -1, 0)
    paired = np.isfinite(obs).all(axis=2)
    daily = avg((graph - y) ** 2 - (own - y) ** 2, paired, 0)
    lo, hi = interval(daily)
    delta = avg((graph - y) ** 2 - (own - y) ** 2, paired, 1)

    def mean(x):
        return float(np.nanmean(avg(x, paired, 0)))

    return dict(
        stocks=int(paired.any(axis=1).sum()),
        pairs=int(paired.sum()),
        possible=int(paired.size),
        potential_days=paired.shape[1],
        days=int(paired.any(axis=0).sum()),
        signals=int((np.isfinite(own) & np.isfinite(graph)).sum()),
        improved=int((delta < 0).sum()),
        own=mean((own - y) ** 2),
        graph=mean((graph - y) ** 2),
        own_hit=mean((own >= 0.5) == y),
        graph_hit=mean((graph >= 0.5) == y),
        delta=float(np.nanmean(daily)),
        lo=float(lo),
        hi=float(hi),
    )


def passes(result):
    return (
        result["stocks"] >= 80
        and result["days"] >= 0.8 * result["potential_days"]
        and result["hi"] < 0
        and result["graph"] < 0.25
    )


def mask_labels(row, days, matched):
    paired = np.array([str(d) in matched for d in days])
    result = row.copy()
    result[~(paired[4:-1] & paired[5:]), 2] = np.nan
    return result


def evaluate(cache, upstream_dir, confirm=False, supplement=False):
    if supplement and not confirm:
        raise ValueError("补查只能用于双来源核对")
    groups = json.loads((cache / "groups.json").read_bytes())
    validate_groups(groups)
    pairs = load_models()
    manifest = json.loads((upstream_dir / "sources.json").read_bytes())
    fingerprint = sha256()

    def checked(folder, code, meta):
        raw = (folder / (code + ".json")).read_bytes()
        if meta["symbol"] != code or digest(raw) != meta["sha256"]:
            raise ValueError("行情清单不符 " + code)
        fingerprint.update((code + ":" + meta["sha256"] + "\n").encode())
        return series(raw, code)

    sources = {s: checked(upstream_dir, s, manifest[s + ".json"]) for s in run.STOCKS}
    calendar = np.unique(np.concatenate([value[0] for value in sources.values()]))
    if calendar[-1] != np.datetime64(END):
        raise ValueError("上游日线截止日不符")
    upstream = {code: run.changes(align(calendar, data)[0]) for code, data in sources.items()}
    summary = {
        "model_sha256": PIN,
        "end": str(END),
        "templates": len(pairs),
        "groups": {},
        "missing": {},
        "reserve": len(groups["reserve"]),
    }
    summary["label_check"] = "both_sources" if confirm else "primary"
    if supplement:
        summary["label_check"] = "both_sources_supplemented"
    for key in ("A", "B"):
        rows, missing = [], []
        for code in groups[key]:
            meta = cache / "prices" / (code + ".source")
            if not meta.exists():
                missing.append(code)
                fingerprint.update((code + ":missing\n").encode())
                rows.append(np.full((len(calendar) - 5, 3), np.nan))
                continue
            data = checked(meta.parent, code, json.loads(meta.read_bytes()))
            close, op = align(calendar, data)
            row = observations(pairs, close, op, upstream)
            if confirm:
                row = mask_labels(row, calendar, crosscheck.matched_days(cache, code, supplement))
                for start, _ in crosscheck.PERIODS:
                    path = crosscheck.audit_file(cache, code, start, supplement)
                    fingerprint.update(
                        (digest(path.read_bytes()) if path.exists() else "missing").encode()
                    )
            rows.append(row)
        both = np.stack(rows)
        summary["missing"][key] = missing
        summary["groups"][key] = {}
        for name, (start, end) in PERIODS.items():
            valid = (calendar[3:-2] >= np.datetime64(start)) & (calendar[5:] <= np.datetime64(end))
            summary["groups"][key][name] = metrics(both[:, valid])
    summary["inputs_sha256"] = fingerprint.hexdigest()
    summary["candidate"] = all(
        passes(m) for group in summary["groups"].values() for m in group.values()
    )
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("upstream", type=Path)
    parser.add_argument(
        "--confirm", action="store_true", help="只评价两次开盘都通过跨来源核对的方向"
    )
    parser.add_argument("--supplement", action="store_true", help="与 --confirm 一起运行补查")
    args = parser.parse_args()
    print(
        json.dumps(
            evaluate(args.cache, args.upstream, args.confirm, args.supplement),
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )
    )
