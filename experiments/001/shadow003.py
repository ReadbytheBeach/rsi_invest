"""实验 003.1。只读已封存的模拟记录，历史与前瞻共享判断函数。"""

from datetime import date, timedelta
from hashlib import sha256
import json
from math import isfinite

import bj
import ledger

START = "2026-12-31"
VERSION = "003.1"
WINDOW = 20
HORIZON = 5


def relation(before, after):
    """现金与对照同时胜出才标记失效，按分交叉相乘避免相等时误判。"""
    a, b = before
    x, y = after
    if x < a and x * b < y * a:
        return -1
    if x > a and x * b > y * a:
        return 1
    return 0


def regimes(points):
    """points 为两账户的收盘权益（分）或 None。每个状态只使用当日及以前数据。"""
    result, streak, mode = [], 0, "active"
    for i, pair in enumerate(points):
        if pair is None:
            streak = 0
        else:
            streak += 1
        if streak <= WINDOW:
            result.append(None)
            continue
        change = relation(points[i - WINDOW], pair)
        if change:
            mode = "paused" if change < 0 else "active"
        result.append(mode)
    return result


def segments(points, modes):
    """固定日历锚点。包括缺失、尚未到期的判断，不向后滑动挑日期。"""
    for i in range(WINDOW, len(points), HORIZON):
        end = i + HORIZON
        if modes[i] is None or None in points[i : end + 1]:
            outcome = "missing"
        elif end >= len(points):
            outcome = "pending"
        else:
            outcome = "bad" if relation(points[i], points[end]) < 0 else "other"
        yield i, modes[i], outcome


def counts(blocks):
    totals = dict(missing=0, pending=0, active=dict(n=0, bad=0), paused=dict(n=0, bad=0))
    for _, mode, outcome in blocks:
        if outcome in ("missing", "pending"):
            totals[outcome] += 1
        else:
            totals[mode]["n"] += 1
            totals[mode]["bad"] += int(outcome == "bad")
    return totals


def pace(current, previous):
    if not current:
        return "cash"
    if current["probability"] > 0.52:
        return "fast"
    if previous and current["code"] == previous["code"]:
        return "confirmed"
    return "wait"


def attribution(rounds):
    """每笔由原账户实际成交的完整回合以分计。同一笔不计复利与替代交易。"""
    skipped = [pnl for wait, pnl in rounds if wait]
    return dict(
        closed=len(rounds),
        skipped=len(skipped),
        saved=-sum(x for x in skipped if x < 0) / 100,
        missed=sum(x for x in skipped if x > 0) / 100,
        losses=sum(x < 0 for x in skipped),
        gains=sum(x > 0 for x in skipped),
        flat=skipped.count(0),
    )


def cents(value):
    if type(value) not in (int, float) or not isfinite(value) or value <= 0:
        raise ValueError("权益不可用")
    return round(value * 100)


def account(row, key):
    state = row.get(key) or {}
    if state.get("day") != row.get("day") or row.get("status") or state.get("unverified"):
        return None
    try:
        cents(state["equity"])
    except (KeyError, ValueError):
        return None
    return state


def sessions(rows):
    days = [row["day"] for row in rows]
    if not days or days != sorted(set(days)):
        raise ValueError("日期重复或倒序")
    source = {r["day"]: r for r in rows}
    day = date(2026, 12, 28)
    while day <= date.fromisoformat(days[-1]):
        if bj._session(day):
            yield source.get(str(day), {"day": str(day)})
        day += timedelta(days=1)


def opportunity(row, main, candidate, previous):
    if not main:
        return "missing"
    if main.get("position"):
        return "held"
    order = main.get("order") or {}
    if not order:
        return "blocked" if candidate else "cash"
    if (
        order.get("side") != "buy"
        or order["day"] != row["day"]
        or not candidate
        or order["code"] != candidate["code"]
    ):
        raise ValueError("开仓信号与封存计划不符")
    return pace(candidate, previous)


def completed(data, main, actions):
    """先从原买入计划找下一交易日的成交，再在平仓时计算含费权益差。"""
    rounds = []
    holding = None
    unfilled = missing = pending = 0
    for i, state in enumerate(main):
        if i == 0:
            continue
        prev = data[i - 1]["day"]
        planned = prev >= START and actions[i - 1] in ("fast", "confirmed", "wait")
        if not state:
            missing += int(planned) + int(holding is not None)
            holding = None
            continue
        trades = state.get("trades", [])
        if len(trades) > 1:
            raise ValueError("沪深每日最多一笔")
        trade = trades[0] if trades else {}
        if planned:
            order = main[i - 1]["order"]
            if not trade:
                unfilled += 1
            elif (
                trade["side"] != "buy"
                or trade["day"] != data[i]["day"]
                or trade["signal_day"] != prev
                or trade["code"] != order["code"]
                or trade["qty"] != order["qty"]
                or holding
            ):
                raise ValueError("计划与实际买入不一致")
            else:
                holding = (trade["code"], actions[i - 1] == "wait", cents(main[i - 1]["equity"]))
        if holding and trade.get("side") == "sell":
            code, wait, before = holding
            if code != trade["code"] or state.get("position") or trade["day"] != data[i]["day"]:
                raise ValueError("回合未配对")
            rounds.append((wait, cents(state["equity"]) - before))
            holding = None
    if data and data[-1]["day"] >= START:
        pending = int(actions[-1] in ("fast", "confirmed", "wait"))
    return dict(
        **attribution(rounds),
        open=int(holding is not None),
        pending=pending,
        unfilled=unfilled,
        missing=missing,
    )


def review(rows):
    data = list(sessions(rows))
    day = rows[-1]["day"]
    main = [account(r, "main") for r in data]
    own = [account(r, "own") for r in data]
    points = [
        (cents(a["equity"]), cents(b["equity"])) if a and b else None for a, b in zip(main, own)
    ]
    modes = regimes(points)
    actions, previous = [], None
    for row, state in zip(data, main):
        candidate = ledger.pick(row["day"], row["signals"]) if state else None
        actions.append(opportunity(row, state, candidate, previous))
        previous = candidate
    streak = 0
    for point in reversed(points):
        if point is None:
            break
        streak += 1
    latest = data[-1]["day"] == day
    blocked = sum(a == "blocked" and r["day"] >= START for a, r in zip(actions, data))
    inputs = [
        [
            r["day"],
            p,
            a,
            (m or {}).get("equity"),
            (m or {}).get("order"),
            (m or {}).get("trades"),
            r.get("signals"),
        ]
        for r, p, a, m in zip(data, points, actions, main)
    ]
    return dict(
        version=VERSION,
        day=day,
        asof=data[-1]["day"],
        streak=streak,
        mode=modes[-1],
        action=actions[-1] if latest else "closed",
        blocked=blocked,
        edge=counts(segments(points, modes)),
        pace=completed(data, main, actions),
        inputs_sha256=sha256(
            json.dumps(inputs, sort_keys=True, allow_nan=False).encode()
        ).hexdigest(),
    )


def markdown(result):
    if result["version"] != VERSION:
        raise ValueError("规则版本变化")
    labels = {
        "fast": "高于 52%，按原节奏",
        "confirmed": "同股连续确认，按原节奏",
        "wait": "未连续确认，等下个交易日复核",
        "cash": "没有超过门槛的候选",
        "held": "已有持仓，原退出规则照常",
        "blocked": "原规则未形成可执行买单",
        "missing": "当日数据待核",
        "closed": "休市，无新判断",
    }
    edge, s = result["edge"], result["pace"]
    a, b = edge["paused"], edge["active"]
    state = {
        "paused": "观察暂停新仓",
        "active": "观察放行",
        None: f"有效收盘记录 {result['streak']}/21，暂不判断",
    }[result["mode"]]
    warning = (
        ["**历史输入发生变化。** 以下按新数据复算，之前公布的判断保留，需核对修订原因。", ""]
        if result.get("revised")
        else []
    )
    return "\n".join(
        [
            "## [两项规则的每日复验](../experiments/003/README.md) · 003.1",
            "",
            f"沪深模拟记录截至 {date.fromisoformat(result['asof'])}。只作观察，不改变委托。",
            "",
            *warning,
            f"- **识别优势失效**　{state}。到期的暂停 {a['n']} 段中误报 {a['n'] - a['bad']} 段，放行 {b['n']} 段中"
            f"漏判 {b['bad']} 段。待到期 {edge['pending']} 段，缺数据 {edge['missing']} 段。",
            f"- **行动节奏**　{labels[result['action']]}。完整回合 {s['closed']} 笔，"
            f"其中等待会跳过 {s['skipped']} 笔，避开亏损 {s['saved']:.2f} 元，错过净利 {s['missed']:.2f} 元。",
            f"- **另列**　原规则未生成买单 {result['blocked']} 次，未成交 {s['unfilled']} 次，"
            f"待执行 {s['pending']} 次，未平仓 {s['open']} 笔，无法配对 {s['missing']} 次。",
        ]
    )
