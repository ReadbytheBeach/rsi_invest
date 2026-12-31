"""Close-only controls. A decision can veto a new entry, never create a fill."""
from datetime import date, datetime, time
import json
import re

import bj
import book
import fetch
import hk
import learning
import portfolio

UNIVERSE = frozenset(book.NAMES) | frozenset(bj.NAMES)


def read_alerts(cache, day):
    """Only accept the day's locally timestamped, pre-cutoff disclosure scan."""
    try:
        data = json.loads((cache/"alerts"/f"{day}.json").read_bytes())
        observed = datetime.fromisoformat(data["observed_at"])
        if observed.tzinfo is None:
            return None
        local = observed.astimezone(fetch.CN)
        if data["day"] != day or str(local.date()) != day or not time(18, 42) <= local.time() < time(18, 45):
            return None
        if not set(data["checked"]) <= UNIVERSE:
            return None
        for item in data["events"]:
            age = (local.date() - date.fromisoformat(item["day"])).days
            if (item["code"] not in data["checked"] or not 0 <= age <= 6
                    or item["kind"] not in ("不可抗力风险", "灾害事故风险", "责令停产停业风险")
                    or not re.fullmatch(r"https://static.cninfo.com.cn/finalpage/" + item["day"]
                                        + r"/[0-9]+[.]pdf", item["source"], re.I)):
                return None
        return data
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def assess(row, history, alerts):
    day = row["day"]
    trading = date.fromisoformat(day)
    log, _ = portfolio.transactions(history + [row])
    # Do not learn from a theoretical settlement date if a failed HK update left it pending.
    south = row["hk"]
    if south.get("report_day") != day or any(item["due"] <= day for item in south.get("unsettled", [])):
        last = south.get("report_day", "0001-01-01")
        log = [t for t in log if t["market"] != "港股通" or
               (t.get("due") and t["due"] <= last and not any(
                   u["due"] == t["due"] for u in south.get("unsettled", [])))]
    review = learning.review(day, log)
    valid = [v for code, v in row["changes"].items() if code in book.NAMES and v is not None]
    fallen = sum(round(v, 10) <= -.03 for v in valid)
    shock = bj._session(trading) and fallen >= 6
    paused = bj.paused(day)
    if paused:
        row["bj"] = bj.suspended(row["bj"], day)
        review.pop("北交所", None)
    universe = frozenset(book.NAMES) if paused else UNIVERSE
    checked = sorted(set((alerts or {}).get("checked", [])) & universe)
    events = [e for e in (alerts or {}).get("events", []) if e["code"] in universe]
    policy = dict(day=day, review=review, shock=bool(shock), fallen=fallen,
                  checked=checked, events=events, observed_at=(alerts or {}).get("observed_at"),
                  actions={}, trading_day=bj._session(trading))
    if paused:
        policy["announcement_count"] = len(universe)
    for key in ("main", "own", "bj", "hk"):
        if paused and key == "bj":
            continue
        state = row[key]
        market = portfolio.MARKETS["main" if key == "own" else key][0]
        record = review[market]
        is_hk = key == "hk"
        if is_hk and not hk.south(trading):
            # A weekend forecast must not resurrect a previously vetoed Friday plan.
            if history:
                prev = history[-1]["hk"]
                still_valid = (prev.get("next") or "") > day
                row[key] = dict(state, next=prev.get("next") if still_valid else None,
                                target=prev.get("target") if still_valid else None,
                                scores=prev.get("scores", {}) if still_valid else {},
                                samples=prev.get("samples", 0) if still_valid else 0,
                                entry_rule=prev.get("entry_rule") if still_valid else None)
            continue
        if state.get("day") != day or (key in ("main","own") and row.get("status")):
            continue
        if is_hk:
            if "entry_rule" in state:
                state = {k: v for k, v in state.items() if k != "entry_rule"}
                row[key] = state
            code = state.get("target")
            p = state.get("scores", {}).get(code)
        else:
            order = state.get("order") or {}
            code = order.get("code") if order.get("side") == "buy" else None
            p = (state.get("pending") or {}).get("probability")
        if not code or state.get("position"):
            continue
        reasons = []
        if shock:
            reasons.append(f"沪深样本有 {fallen} 只跌幅达到 3%，暂停新增仓位")
        incident = next((x for x in events if x["code"] == code), None)
        if incident:
            reasons.append(f"{incident['day']} 公告提示{incident['kind']}，暂缓买入")
        if not is_hk and code not in checked:
            reasons.append("公告覆盖不足，暂缓买入")
        if p is None or p <= record["threshold"]:
            reasons.append("预测未超过复盘后的开仓门槛")
        rule = dict(day=day, code=code, probability=p, threshold=record["threshold"],
                    n=record["n"], blocked=bool(reasons), reason="。".join(reasons))
        updated = dict(state, entry_rule=rule)
        if reasons:
            updated["target" if is_hk else "order"] = None
        row[key] = updated
        policy["actions"][key] = rule
    row["policy"] = policy


def market_text(row, key, detail):
    text, instruction = detail["markdown"], detail.get("instruction")
    if instruction:
        replacement = portfolio.veto(row[key])
        if key == "hk" and not hk.south(date.fromisoformat(row["day"])) and not replacement:
            replacement = "休市，沿用上一交易日有效预案"
        if replacement:
            return text.replace(instruction, replacement.rstrip("。") if key == "hk" else replacement)
    return text


def summary(row):
    policy = row.get("policy")
    if not policy:
        return ""
    lines = ["## 本期逐日复盘与异常情况", ""]
    paused = row.get("bj", {}).get("paused")
    if paused:
        lines.append("北交所暂停交易，资金独立保留，不参与选股、下单或开仓门槛调整。")
    if policy["trading_day"]:
        count = policy.get("announcement_count", len(UNIVERSE))
        area = "沪深" if paused else "沪深与北交所"
        lines.append(f"开仓前已检查 {len(policy['checked'])} / {count} 只{area}样本的公告。"
                     "仅覆盖可核验标题，缺失不视为安全。港股通另核验可交易状态。")
        if policy["shock"]:
            lines.append(f"有 {policy['fallen']} 只沪深样本跌幅达到 3%，下一交易日暂停新开仓。")
    else:
        lines.append("境内休市，保留此前已封存计划。")
    for event in policy["events"]:
        lines.append(f"- {event['day']} · {portfolio.STOCKS[event['code']]} · "
                     f"[{event['kind']}]({event['source']})")
    lines.extend(["", "| 市场 | 近 20 日已确认配对 | 平均净收益率 | 下次生成买入预案的门槛 |",
                  "|---|---:|---:|---:|"])
    for name, data in policy["review"].items():
        mean = "—" if not data["n"] else f"{data['mean_return']:+.2%}"
        lines.append(f"| {name} | {data['n']} | {mean} | 高于 {data['threshold']:.0%} |")
    for key in ("main","bj","hk"):
        message = portfolio.veto(row[key])
        if message:
            lines.append(f"\n**{portfolio.MARKETS[key][0]}**　{message}")
    lines += ["", "仅用已完成的交易调整新买入门槛。止买不影响原有卖出，缺少成交证据时不补单。"
              "样本不足时沿用原门槛，阈值是待检验的试验参数。", ""]
    return "\n".join(lines)
