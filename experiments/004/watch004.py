"""独立盘后筛选与只读晚报。行情和名单单独封存，无账户和下单接口。"""

from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import mean
import sys
import tempfile

import quotes
import screen

sys.path.append(str(Path(__file__).resolve().parents[1] / "001"))
import bj  # noqa: E402

START = date(2026, 12, 31)
LAST = date.fromisoformat(bj.EXIT)
TITLE = "## [扩大观察范围](../experiments/004/README.md) · 仅研究"
NO_DATA = "今日观察数据未通过核验，暂停筛选，不影响模拟账本。"


def digest(payload):
    return sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()


def plan_for(day, bars):
    plan = screen.select(bars)
    if day == LAST:
        # 尾日保留报价供评价上一份名单，不产生到期日超出本期的信号。
        plan["picks"] = []
    return plan


def check(day, record):
    dt = datetime.fromisoformat(record["asof"])
    end = datetime.fromisoformat(record["sealed"])
    if (
        not end.tzinfo
        or end.utcoffset() != timedelta(hours=8)
        or end.date() != day
        or end < dt
        or end.time() >= time(18, 30)
        or record["version"] != screen.VERSION
        or record["pool"] != screen.PIN
        or not dt.tzinfo
        or dt.utcoffset() != timedelta(hours=8)
        or dt.date() != day
        or not time(17, 30) <= dt.time() < time(18, 30)
        or not START <= day <= LAST
        or not bj._session(day)
    ):
        raise ValueError("筛选版本或时间不符")
    data = record["data"]
    labels = [*data["bars"], *data["missing"], *data["conflicts"], *data["excluded"]]
    if (
        sorted(labels) != screen.CODES
        or not all(screen.valid(b) for b in data["bars"].values())
        or record["plan"] != plan_for(day, data["bars"])
    ):
        raise ValueError("快照覆盖或复算不符")
    return record


def read(folder, day):
    path = folder / (str(day) + ".json")
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_bytes())
        if digest(payload["record"]) != payload["sha256"]:
            raise ValueError("快照被修改")
        return check(day, payload["record"])
    except (KeyError, ValueError, OSError, TypeError, AttributeError):
        return None


def collect(cache, now, clock=datetime.now):
    if now.tzinfo is None:
        raise ValueError("缺少时区")
    now = now.astimezone(quotes.CN)
    day = now.date()
    if not (
        START <= day <= LAST and bj._session(day) and time(17, 30) <= now.time() < time(18, 30)
    ):
        return None
    folder = cache / "watch004"
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    target = folder / (str(day) + ".json")
    if target.exists():
        saved = read(folder, day)
        if not saved:
            raise ValueError("已封存资料不可用，保留原件")
        return saved
    data = quotes.collect(folder / "raw" / str(day), screen.CODES, now)
    record = check(
        day,
        dict(
            asof=now.isoformat(),
            sealed=clock(quotes.CN).isoformat(),
            version=screen.VERSION,
            pool=screen.PIN,
            data=data,
            plan=plan_for(day, data["bars"]),
        ),
    )
    with tempfile.NamedTemporaryFile(dir=folder, mode="w", encoding="utf-8") as f:
        json.dump(dict(record=record, sha256=digest(record)), f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
        os.link(f.name, target)
    return record


def follow(previous, current):
    if not previous or not current:
        return {}
    return screen.score(previous["plan"], current["data"]["bars"])


# 2026-12-31 收盘后核验，来源与业务边界见 ai-pharma.md。仅读取筛选结果。
DRUG_RESEARCH = {
    "600196.SS": "复宏汉霖 HLX3901 · I 期首例给药",
    "000963.SZ": "HDM1013 · 临床试验申报前开发",
    "600276.SS": "AI 药物发现平台应用",
    "000661.SZ": "AI 早期药物研发应用",
}
SERVICES = ("300347.SZ", "002821.SZ")


def pharma_note(packet):
    """固定展示重点股。组间比较只用六只完整的同日行情。"""
    bars = packet["data"]["bars"]
    picked = {p["code"] for p in packet["plan"]["picks"]}
    moves = screen.returns({s: bars[s] for s in (*DRUG_RESEARCH, *SERVICES) if s in bars})

    def change(s):
        return f"{float(moves[s]):+.2%}" if s in moves else "缺数据"

    lines = [
        "### [AI 药物研发](../experiments/004/ai-pharma.md) · 医药组重点",
        "",
        "研发依据核验于 2026-12-31。日内涨幅按开盘到收盘计算，固定展示不增加模拟委托。",
        "",
        "| 重点公司 | 已披露的研发进展 | 日内涨幅 | 全池筛选 |",
        "|---|---|---:|---|",
    ]
    for code, evidence in DRUG_RESEARCH.items():
        status = "入选" if code in picked else "未入选"
        if code not in moves:
            status = "未评价"
        elif packet["asof"][:10] == str(LAST):
            status = "期末停选"
        lines.append(
            f"| {code[:6]} {screen.NAMES[code]} | {evidence} | {change(code)} | {status} |"
        )
    refs = "、".join(f"{screen.NAMES[s]} {change(s)}" for s in SERVICES)
    if len(moves) == len(DRUG_RESEARCH) + len(SERVICES):
        research = float(mean(moves[s] for s in DRUG_RESEARCH))
        services = float(mean(moves[s] for s in SERVICES))
        result = (
            f"研发组等权 {research:+.2%}，服务组等权 {services:+.2%}，"
            f"组间差额 {(research - services) * 100:+.2f} 个百分点。股价差异不能归因于 AI。"
        )
    else:
        result = "数据不足，跳过组间比较。"
    lines.extend(["", f"研发服务参照为{refs}。{result}"])
    return "\n".join(lines)


def note(cache, day):
    """报告只读截至指定日期的独立封存包；缺少上一交易日不顺延。"""
    asof = date.fromisoformat(day)
    if asof < START or day > bj.FINAL:
        return ""
    folder = cache / "watch004"
    sessions = []
    d = START
    while d <= min(asof, LAST):
        if bj._session(d):
            sessions.append(d)
        d += timedelta(days=1)
    packets = [read(folder, d) for d in sessions]
    rows = [TITLE, ""]
    current = packets[-1]
    if sessions[-1] != asof:
        rows.append(f"休市，不新增观察名单。最近一个交易日为 {sessions[-1]}。")
    elif not current:
        rows.append(NO_DATA)
    else:
        plan, data = current["plan"], current["data"]
        rows.append(
            f"新增沪深观察范围共 199 只，双源有效 {plan['valid']} 只，其中日内上涨 {plan['up']} 只。缺失或无效 {len(data['missing'])} 只，"
            f"两源冲突 {len(data['conflicts'])} 只，状态等原因排除 {len(data['excluded'])} 只。"
            "观察结果不生成委托。"
        )
        if asof == LAST:
            rows.append("本期最后一个交易日，只评价上期名单，不再新增。")
        elif plan["valid"] < screen.MINIMUM:
            rows.append("有效样本不足 160 只，今日暂停筛选。")
        elif not plan["picks"]:
            rows.append("48 只重点观察股中，今日没有符合全部条件的股票。")
        else:
            rows.extend(
                [
                    "",
                    f"开盘到收盘涨幅的上四分位门槛为 {plan['cutoff']:+.2%}。"
                    "每组最多保留一只，简称沿用研究名单，以代码为准。",
                    "",
                    "| 重点观察 | 研究组 | 组内上涨 / 有效 | 日内涨幅 | 收盘在当日区间的位置 |",
                    "|---|---|---:|---:|---:|",
                ]
            )
            for p in plan["picks"]:
                code = p["code"]
                rows.append(
                    f"| {code[:6]} {screen.NAMES[code]} | {p['group']} | {p['up']} / {len(p['peers'])} "
                    f"| {p['move']:+.2%} | {p['location']:.0%} |"
                )
    rows.append("")
    daily = []
    for i in range(1, len(packets)):
        diffs = follow(packets[i - 1], packets[i])
        if diffs:
            daily.append(sum(diffs.values()) / len(diffs))
        if i == len(packets) - 1 and sessions[i] == asof:
            prev = packets[i - 1]
            if not prev:
                rows.append("上一交易日缺少有效封存，今日不补评。")
            elif prev["plan"]["picks"]:
                changes = "、".join(
                    f"{p['code'][:6]} {diffs[p['code']] * 100:+.2f} 个百分点"
                    if p["code"] in diffs
                    else f"{p['code'][:6]} 缺可比数据"
                    for p in prev["plan"]["picks"]
                )
                rows.append(
                    f"{sessions[i - 1]} 入选股今日开盘至收盘相对同组其他股均值的差额如下。\n\n{changes}。"
                )
    rows.append(
        f"本期已有 {len(daily)} 个可评分日，其中 {sum(x > 0 for x in daily)} 天领先，"
        f"日均差额 {sum(daily) / len(daily) * 100:+.3f} 个百分点。未扣交易费用。"
        if daily
        else "尚无可评分的前瞻结果。未扣交易费用，不能据此判断盈利。"
    )
    if sessions[-1] == asof and current and current["plan"]["valid"] >= screen.MINIMUM:
        rows.extend(["", pharma_note(current)])
    return "\n".join(rows)


if __name__ == "__main__":
    result = collect(Path(os.environ["PAPER_CACHE"]), datetime.now(quotes.CN))
    if result:
        print("004.1 coverage", result["plan"]["valid"], "picks", len(result["plan"]["picks"]))
