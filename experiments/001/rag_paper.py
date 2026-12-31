"""从已封存的实验证据生成可按日期检索的纸面交易事实，不读网络或修改账户。"""

from collections import defaultdict
from datetime import date, time
import re

import bj
import hk
import portfolio


MARKETS = {k: v[0] for k, v in portfolio.MARKETS.items()}
FIRST = str(hk.FIRST)
SEED = "2026-12-27"


def _paper(day):
    return f"paper/{day}.json"


def _fact(day, key, kind, topic, body, code="", prob=None, sources=None, **extra):
    market = MARKETS[key]
    stock = f" {portfolio.STOCKS[code]} {code}" if code else ""
    return dict(id=f"paper:{day}:{key}:{topic}", kind=kind, code=code, day=day,
                available=day, prob=prob, market=market,
                text=f"{day} {market}{stock}。{body}",
                sources=list(dict.fromkeys(sources or [_paper(day)])), **extra)


def _leader(row, key):
    scores = portfolio.ranking(row, key)
    if not scores:
        return "", None
    code = max(scores, key=scores.get) if key == "hk" else min(scores, key=lambda c: (-scores[c], c))
    return code, scores[code]


def _opening(opening, seed):
    if (opening.get("day") != FIRST or opening.get("phase") != "盘前快照"
            or opening.get("trades") or opening.get("trade_count")):
        raise ValueError("盘前证据必须来自首日无成交快照")
    markets = {m["name"]: m for m in opening["markets"]}
    for key, name in MARKETS.items():
        if name not in markets:
            continue
        record = markets[name]
        reason = record["reason"]
        sources = [f"reports/{FIRST}-preopen.json"]
        code, prob = "", None
        if seed:
            code, prob = _leader(seed, key)
            sources.append(_paper(SEED))
        elif match := re.search(r"上涨概率最高，为 ([0-9.]+)%", reason):
            code = next((c for c, n in portfolio.STOCKS.items() if n+"上涨概率最高" in reason), "")
            prob = float(match[1]) / 100
        yield _fact(FIRST, key, "plan", "open", "盘前预案。" + reason + record["plan"],
                    code, prob, sources)


def _plan(row, key):
    day, state = row["day"], row[key]
    if key == "bj" and state.get("paused"):
        return _fact(day, key, "decision", "paused", "北交所暂停交易，资金单独保留，不生成买卖计划。")
    code, p = _leader(row, key)
    if day == SEED:
        if code:
            body = f"期初封存 {state['day']} 的{portfolio.MODELS[key]}首选，上涨概率 {p:.2%}。未回填成交。"
            return _fact(day, key, "decision", "seed", body, code, p)
        return
    if (day >= bj.EXIT or state.get("day") != day or (key == "main" and row.get("status"))
            or (key == "hk" and state.get("report_day") != day)):
        return
    rule = state.get("entry_rule") or {}
    order, pos = state.get("order"), state.get("position")
    if rule.get("blocked"):
        return _fact(day, key, "risk", "blocked", "新开仓被否决。" + portfolio.veto(state),
                     rule["code"], rule["probability"], threshold=rule["threshold"])
    if pos:
        code = pos["code"]
        p = portfolio.ranking(row, key).get(code)
        if key == "hk" and state.get("notes"):
            note = state["notes"][0].rstrip("。") + "。"
        else:
            note = ""
        body = note + portfolio.next_plan(row, key, state)
    elif order or state.get("target"):
        body = portfolio.next_plan(row, key, state)
    elif code:
        review = row.get("policy", {}).get("review", {}).get(MARKETS[key], {})
        threshold = rule.get("threshold", review.get("threshold", .50))
        why = f"未超过 {threshold:.0%} 门槛。" if p <= threshold else ""
        if key != "hk" and day == bj.STOP_BUYS:
            why = "期末停止开仓。"
        elif state.get("pending"):
            why += "".join(n for n in state["notes"] if "不报买单" in n)
        body = f"{portfolio.MODELS[key]}首选上涨概率 {p:.2%}。{why}未安排新买入。"
    else:
        return
    return _fact(day, key, "plan", "close", "收盘后。" + body, code, p)


def _miss(row, prev, key):
    day, state, prior = row["day"], row[key], prev[key]
    if key == "bj" and state.get("paused"):
        return
    if not (hk.south if key == "hk" else bj._session)(date.fromisoformat(day)):
        return
    stale = (state.get("report_day" if key == "hk" else "day") != day
             or (key == "main" and row.get("status")))
    order = prior.get("order") or {}
    if key == "main" and day == FIRST:
        order = prior.get("pending") or order
    code = order.get("code") or prior.get("target")
    if not code and (key == "hk" or stale):
        code = (prior.get("position") or {}).get("code")
    if not code and not stale:
        return
    reason = portfolio.decision(row, prev, key, state, [], False)
    if state.get("action_hold"):
        reason = "疑似公司行动，核实前暂停交易和估值。"
    return _fact(day, key, "risk" if stale else "decision", "miss",
                 "未成交。" + reason, code or "", portfolio.ranking(prev, key).get(code),
                 [_paper(prev["day"]), _paper(day)])


STAGES = {"pre": "盘前", "open": "开市竞价", "preclose": "收市参考价", "close": "收市竞价"}


def quote_gaps(cache, day, *, pre_only=False):
    """只保留指定股票、合法时段及固定分类，禁止写出报价或上游报错原文。"""
    when = date.fromisoformat(day)
    if not hk.FIRST <= when <= hk.LAST or not hk.south(when):
        return []
    records = hk._evidence(cache, when)
    gaps = []
    for stage in STAGES:
        if pre_only and stage != "pre":
            continue
        packet = records.get(stage, {})
        stamp = packet.get("time", "")
        if stamp and time.fromisoformat(stamp).isoformat() != stamp:
            raise ValueError("采集时间格式有误")
        for code in hk.NAMES:
            if code in packet.get("items", {}):
                continue
            category = "无有效快照"
            if code + " RemoteDisconnected" in packet.get("errors", []):
                category = "报价连接中断"
            gaps.append(dict(stage=stage, code=code, time=stamp, reason=category))
    return gaps


def gap_documents(day, gaps, source):
    for item in gaps:
        code, stage = item["code"], item["stage"]
        when = item["time"] + " " if item["time"] else ""
        text = (f"{when}{STAGES[stage]}数据缺口。{item['reason']}，缺少可核验的行情证据。"
                "仅记录数据质量，不推断停牌或买卖原因。")
        yield _fact(day, "hk", "quality", stage + ":" + code, text, code, sources=[source])


def _policy(row, previous, seen):
    day, policy = row["day"], row.get("policy", {})
    for key, name in MARKETS.items():
        review = policy.get("review", {}).get(name)
        if review and review != previous.get("review", {}).get(name):
            yield _fact(day, key, "decision", "review", "复盘开仓门槛。" + review["reason"],
                        threshold=review["threshold"], n=review["n"])
    if policy.get("shock"):
        body = f"{policy['fallen']} 只样本跌幅达到 3%，下一交易日暂停各交易账户新增仓位，不限制卖出。"
        yield _fact(day, "main", "risk", "shock", body)
    for event in policy.get("events", []):
        code, kind, when = event["code"], event["kind"], event["day"]
        key = "bj" if code in bj.NAMES else "main"
        if (code not in portfolio.STOCKS or kind not in ("不可抗力风险", "灾害事故风险", "责令停产停业风险")
                or code not in policy.get("checked", []) or when > day
                or (code, kind, when) in seen):
            continue
        seen.add((code, kind, when))
        if (row[key].get("entry_rule") or {}).get("code") == code and portfolio.veto(row[key]):
            continue
        yield _fact(day, key, "risk", f"event:{code}:{when}:{kind}",
                    f"{when} 公告标题提示{kind}，仅作风险筛查。", code)


def _result(sale, buy, day):
    pnl, rate = sale["pnl"], sale["return_rate"]
    body = (f"{sale['entry_day']} 买入，{sale['day']} 卖出。"
            f"扣双边交易费用后配对净盈亏 {pnl:+.2f} 元，收益率 {rate:+.2%}。")
    sources = [*buy["sources"], _paper(sale["day"]), _paper(day)]
    return body, dict(pnl=pnl, rate=rate, prob=buy["prob"], sources=sources)


def _released(day, pending, previous, state, trades):
    """到期记录须已移出待交收队列，并核对本日港股通现金变动（含组合费）。"""
    if not pending or state.get("report_day") != day or "unsettled" not in state:
        return []
    unpaid = {u["due"] for u in state["unsettled"]}
    settled = [sold for sold, (sale, _) in pending.items()
               if sale["due"] <= day and sale["due"] not in unpaid]
    todays = [t for t in trades if t["market"] == MARKETS["hk"]]
    custody = portfolio.MONEY(state["fees"] - previous["fees"] - sum(t["fees"] for t in todays))
    cash = previous["cash"] - custody + sum(t["cash_flow"] for t in todays if t["side"] == "买入")
    cash += sum(pending[sold][0]["cash_flow"] for sold in settled)
    return settled if custody >= 0 and portfolio.MONEY(cash) == state["cash"] else []


def _fills(rows):
    # 期初账户无敏感性记录，禁止 transactions 隐式从次日的盘前文件补取。
    inputs = [dict(r, sensitivity={"day": None}) if r["day"] == SEED and not r.get("sensitivity")
              else r for r in rows]
    log, _ = portfolio.transactions(inputs)
    by_day, opened, pending = defaultdict(list), {}, {}
    for t in log:
        by_day[t["day"]].append(t)
    keys = {name: k for k, name in MARKETS.items()}
    for i, row in enumerate(rows):
        day, south = row["day"], row["hk"]
        for t in by_day[day]:
            key, code = keys[t["market"]], t["code"]
            price = f"{t['price']:.3f} 港元" if key == "hk" else f"{t['price']:.2f} 元"
            body = (f"{t['auction']}模拟{t['side']} {t['qty']} 股，单价 {price}，"
                    f"费用 {t['fees']:.2f} 元。{t['reason']}")
            args = dict(prob=t["probability"], sources=[_paper(rows[i-1]["day"]), _paper(day)])
            if t["side"] == "买入":
                doc = _fact(day, key, "trade", "buy", body, code, **args)
                opened[key] = doc
                yield doc
                continue
            buy = opened.pop(key)
            if key == "hk":
                body += "卖款待交收，尚未确认配对结果。"
                if t["due"] and any(u["side"] == "sell" and u["code"] == code
                                    and u["due"] == t["due"] and u["amount"] == t["cash_flow"]
                                    for u in south.get("unsettled", [])):
                    pending[day] = (t, buy)
            else:
                result, extra = _result(t, buy, day)
                body += result
                extra["sources"].extend(args["sources"])
                args = extra
            yield _fact(day, key, "trade", "sell", body, code, **args)
        if not i or not pending:
            continue
        for sold in _released(day, pending, rows[i-1]["hk"], south, by_day[day]):
            sale, buy = pending.pop(sold)
            body, args = _result(sale, buy, day)
            args["sources"].append(_paper(rows[i-1]["day"]))
            detail = (f"{sold} {sale['auction']}模拟卖出 {sale['qty']} 股，单价 {sale['price']:.3f} 港元，"
                      f"费用 {sale['fees']:.2f} 元。{sale['reason']}")
            yield _fact(day, "hk", "trade", "settled:"+sold, detail + "账本已确认交收。" + body,
                        sale["code"], sold_on=sold, **args)


def paper_documents(rows: list[dict], opening: dict | None = None) -> list[dict]:
    """输入按日递增的封存账本。先产生执行事实，交收确认后另发结果，绝不回写旧文档。"""
    docs, seen = [], set()
    if opening:
        seed = rows[0] if rows and rows[0]["day"] == SEED else None
        docs.extend(_opening(opening, seed))
    docs.extend(_fills(rows))
    for i, row in enumerate(rows):
        prev = rows[i-1] if i else {}
        docs.extend(_policy(row, prev.get("policy", {}), seen))
        docs.extend(gap_documents(row["day"], row.get("quote_gaps", []), _paper(row["day"])))
        for key in MARKETS:
            traded = any(t["day"] == row["day"] for t in row[key].get("trades", []))
            if prev and not traded and (fact := _miss(row, prev, key)):
                docs.append(fact)
            if fact := _plan(row, key):
                docs.append(fact)
    return sorted(docs, key=lambda d: d["available"])
