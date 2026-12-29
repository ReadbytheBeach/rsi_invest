"""只根据封存计划、当时的竞价快照和先前回执模拟南向委托。盘后才入账。"""

from copy import deepcopy
from datetime import date, datetime, time
from decimal import ROUND_CEILING
from hashlib import sha256
import json

import hk


def _clock(value):
    return time.fromisoformat(value).strftime("%H:%M:%S") == value


def _snapshot(snap, day, stage, clock):
    item = snap.get(stage) or {}
    ts = item.get("time")
    if (item.get("day") != str(day) or item.get("stage") != stage or not ts or not _clock(ts)
            or not hk._window(day, stage, ts) or ts > clock):
        raise ValueError("当时没有有效的同日竞价快照")
    return item


def _evidence(snap, day, stage, clock):
    item = _snapshot(snap, day, stage, clock)
    if stage == "preclose":
        # 隔夜持仓可在开盘未成交后重试。收市订单也依赖早间可卖名单和前收。
        item = [_snapshot(snap, day, "pre", clock), item]
    return sha256(json.dumps(item, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _channel(pre, day):
    cn = pre.get("cn") or {}
    if (cn.get("day") != str(day) or cn.get("trading_day") is not True
            or cn.get("closed") != ("下午" if day == hk.HALF else "正常")):
        raise ValueError("上午南向交易服务未确认")
    ts = datetime.fromisoformat(cn.get("quota_time") or "0001-01-01")
    observed = datetime.combine(day, time.fromisoformat(pre["time"]))
    if (ts.date() != day or ts.time() < time(9) or ts.tzinfo is not None
            or not 0 <= (observed - ts).total_seconds() <= 120):
        raise ValueError("南向市场状态时间过期或为未来时点")
    if cn.get("captured"):
        taken = datetime.fromisoformat(cn["captured"])
        if taken.tzinfo is None or not ts <= taken.astimezone(hk.HK).replace(tzinfo=None, microsecond=0) <= observed:
            raise ValueError("南向资料采集时点不符")
    return cn


def _limit(before, code, side):
    item = before["items"].get(code) or {}
    ref, limit = item.get("ref"), item.get(side)
    if not hk._positive(ref) or not hk._positive(limit):
        raise ValueError("缺竞价参考价或限价，暂不拟单")
    expected = hk._price(ref * (1.01 if side == "buy" else .99), side == "sell")
    if expected != limit or hk._price(limit) != limit:
        raise ValueError("限价与参考价或报价档位不符")
    return limit


def _receipt(snap, day, stage, prior):
    records = [r for r in prior if r.get("stage") == stage]
    if len(records) != 1:
        raise ValueError("缺少唯一的前序回执，禁止事后补单")
    r = records[0]
    clock = r["time"]
    if (r["day"] != str(day) or not _clock(clock) or not hk._window(day, stage, clock)
            or r.get("evidence") != _evidence(snap, day, stage, clock)):
        raise ValueError("回执日期、时点或竞价快照已不匹配")
    return r


MISSING_PRINT = "缺有效竞价分笔或时间不符"


def _connection_error(packet, code):
    errors = packet.get("errors") or []
    if any(f"{code} {kind}" in errors for kind in (
            "RemoteDisconnected", "ConnectionResetError", "ConnectionAbortedError", "IncompleteRead")):
        return "连接中断"
    if f"{code} TimeoutError" in errors:
        return "请求超时"
    if any(f"{code} {kind}" in errors for kind in (
            "TemporaryNetworkError", "ConnectionRefusedError", "ConnectionError", "BrokenPipeError", "URLError")):
        return "连接失败"
    if f"{code} HTTPError" in errors:
        return "请求被拒或服务异常"
    return ""


def _opening_gap(packet, code):
    problem = _connection_error(packet, code)
    if code not in packet["items"] and problem:
        return f"开市竞价行情{problem}，缺少可核验的分笔，未确认成交。"
    return MISSING_PRINT


def _verified_print(tick, clock):
    """数据质量检查不使用拟单或限价。撮合另须通过 _print 的全部条件。"""
    try:
        at, price, qty = tick["at"], tick["price"], tick["volume"]
        return (_clock(at) and "09:20:00" <= at <= "09:22:00" and at <= clock
                and hk._positive(price) and hk._price(price) == price
                and type(qty) is int and qty > 0)
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return False


def opening_feedback(day, packet, receipts):
    """逐股区分网络响应、竞价分笔和开市回执。只输出固定分类。"""
    try:
        _snapshot({"open": packet}, day, "open", "09:29:59")
    except (ValueError, TypeError, AttributeError):
        packet = {}
    opened = next((r for r in receipts if r.get("stage") == "open"), None)
    if opened and opened.get("evidence"):
        try:
            _receipt({"open": packet}, day, "open", receipts)
        except (ValueError, TypeError, KeyError):
            return [dict(code=code, connection="待核验", quote="待核验", ticks="待核验",
                         retries=None, verified=False, status="证据不符") for code in hk.NAMES]
    rows = []
    for code in hk.NAMES:
        tick = packet.get("items", {}).get(code, {})
        received = packet.get("received", {}).get(code)
        attempts = packet.get("attempts", {}).get(code)
        problem = _connection_error(packet, code)
        connection = "已返回" if tick or received == ["quote", "ticks"] else problem or "未记录"
        if received is None:
            # 历史快照没有逐接口记录，不推测在哪一步断开。
            quote = ticks = "已返回" if tick else "未记录"
        else:
            quote = "已返回" if "quote" in received else problem or "未取得"
            ticks = ("已返回" if "ticks" in received else
                     "未请求" if "quote" not in received else problem or "未取得")
        status = "缺回执"
        if opened:
            status = "无委托"
            if opened.get("invalid"):
                status = "待核验"
            elif opened.get("code") == code:
                status = opened.get("status")
                if status not in ("未成交", "模拟成交待复核", "无委托"):
                    status = "待核验"
        rows.append(dict(code=code, quote=quote, ticks=ticks, connection=connection,
                         retries=attempts-1 if type(attempts) is int and attempts in (1, 2) else None,
                         verified=_verified_print(tick, packet.get("time")), status=status))
    return rows


def display_reason(cache, receipt):
    """旧回执只在展示时补充原因，必须与当时封存的同一份快照相符。"""
    reason = receipt["reason"]
    if (receipt["stage"] != "open" or receipt["status"] != "未成交"
            or receipt["fills"] or reason != MISSING_PRINT):
        return reason
    try:
        day = date.fromisoformat(receipt["day"])
        snap = hk._evidence(cache / "observations" / "hk", day)
        _receipt(snap, day, "open", [receipt])
        return _opening_gap(snap["open"], receipt["code"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return reason


def _print(snap, day, plan, opening):
    code, side = plan["code"], plan["side"]
    stage = "open" if opening else "close"
    tick = snap[stage]["items"].get(code) or {}
    if (not tick.get("at") or not _clock(tick["at"]) or tick["at"] > snap[stage]["time"]
            or type(tick.get("volume")) is not int):
        # 无尝试次数的历史快照按原口径回放，保留已封存回执。
        if opening and "attempts" in snap[stage]:
            raise ValueError(_opening_gap(snap[stage], code))
        raise ValueError(MISSING_PRINT)
    price = hk._fill(snap, day, code, side, opening)
    if price is None:
        raise ValueError("竞价成交量、报价档位或优于限价的条件未通过")
    return dict(code=code, side=side, price=price, qty=hk.LOTS[code], at=tick["at"], auction=stage)


def _matched(snap, day, prior, opening):
    """重新核验两阶段时点与分笔，未形成回执的快照不能自动转成成交。"""
    before, after = ("pre", "open") if opening else ("preclose", "close")
    plan = _receipt(snap, day, before, prior)
    result = _receipt(snap, day, after, prior)
    code, side = plan["code"], plan["side"]
    if (plan["status"] != "已拟单" or plan["fills"] or result["status"] != "模拟成交待复核"
            or side not in ("buy", "sell") or (not opening and side != "sell")
            or plan["qty"] != hk.LOTS[code] or plan["limit"] != _limit(snap[before], code, side)
            or any(plan[k] != result[k] for k in ("code", "side", "qty", "limit", "origin", "reserved"))):
        raise ValueError("原委托与撮合回执不符")
    fill = _print(snap, day, plan, opening)
    if result["fills"] != [fill]:
        raise ValueError("撮合回执与原始分笔不符")
    return fill


def _ticket(old, day, snap, prior, opening, clock):
    pos = old.get("position")
    if old.get("currency") != "CNY" or not old.get("day") or old["day"] >= str(day) or (
            old.get("report_day") or "") >= str(day):
        raise ValueError("人民币账户或上期封存日期未核实")
    if not pos:
        code = old.get("target")
        scores, rule = old.get("scores", {}), old.get("entry_rule") or {}
        if day > hk.LAST_ENTRY:
            raise ValueError("已过最后开仓日，预留交收时间")
        if not code or old.get("next") != str(day):
            if rule.get("blocked"):
                raise ValueError("上期已暂停开仓。" + rule["reason"])
            if scores and old.get("next") == str(day):
                winner = max(scores, key=scores.get)
                if 0 <= scores[winner] <= .5:
                    raise ValueError(f"上期{hk.NAMES[winner]}居首，{scores[winner]:.2%} 未超过 50% 门槛。")
            raise ValueError("上期没有今日有效的买入预案")
        p, threshold = scores.get(code), rule.get("threshold", .50)
        if (old["day"] != str(hk.session(day, -1)) or not hk._positive(p)
                or threshold not in (.50, .52) or not threshold < p <= 1
                or code != max(scores, key=scores.get)
                or (day > hk.FIRST and not rule)
                or (rule and (rule["blocked"] or rule["code"] != code or rule["probability"] != p
                              or rule["day"] != old["day"]))):
            raise ValueError("候选、信号日或开仓门槛未通过")
    else:
        code = pos["code"]
    if code not in hk.LOTS:
        raise ValueError("不在南向模拟范围")
    pre = _snapshot(snap, day, "pre", clock)
    cn = _channel(pre, day)
    if pos:
        audit = old.get("sources", {})
        if (not audit.get(code, {}).get("yahoo") or not hk._positive(pos.get("last_close"))
                or not hk._positive(pos.get("price")) or pos["day"] >= str(day)
                or not hk._positive(pre["items"].get(code, {}).get("ref"))):
            raise ValueError("原持仓缺前收、价格或公司行动证据，暂缓卖出")
        issue = hk._check_holding(pos, day, {}, audit, snap)
        if issue:
            raise ValueError(issue)
    if not opening:
        if pos:
            if any(r.get("fills") for r in prior):
                raise ValueError("已有盘中成交记录，不能再次卖出原持仓")
        else:
            fill = _matched(snap, day, prior, True)
            if fill["side"] != "buy" or fill["code"] != code:
                raise ValueError("缺本日已撮合的买入回执，禁止卖空")
    side = "sell" if pos or not opening else "buy"
    before = pre if opening else _snapshot(snap, day, "preclose", clock)
    limit = _limit(before, code, side)
    reserved = 0.
    if side == "buy":
        if not isinstance(cn.get("eligible"), list):
            raise ValueError("缺可核验的南向买入名单")
        if not hk._positive(old.get("cash")) or not hk._positive(old.get("available")):
            raise ValueError("缺可用人民币现金")
        why = hk._entry_gate(code, day, cn, snap, min(old["cash"], old["available"]))
        if why:
            raise ValueError(why)
        gross = hk._round(limit * hk.LOTS[code])
        reserved = hk._round((gross + sum(hk.costs(gross).values())) * cn["ref_sell"], ROUND_CEILING)
    elif (not hk._positive(cn.get("ref_buy")) or not isinstance(cn.get("eligible_sell"), list)
          or "0" + code[:4] not in cn["eligible_sell"]):
        raise ValueError("可卖名单或参考汇率未确认")
    return dict(code=code, side=side, qty=hk.LOTS[code], limit=limit,
                reserved=reserved, origin="held" if pos else "today")


def evaluate(previous: dict, now: datetime, snap: dict, prior: list[dict]) -> dict:
    """按香港时间识别当前阶段。只返回该阶段新增的回执，不改持仓和资金。"""
    local = now.astimezone(hk.HK) if now.tzinfo else now
    day, clock = local.date(), local.strftime("%H:%M:%S")
    stage = next((s for s in hk.STAGES if hk._window(day, s, clock)), "")
    out = dict(day=str(day), time=clock, stage=stage, code="", side="", qty=0,
               limit=None, reserved=0., fills=[], status="无委托", reason="")
    if not hk.FIRST <= day <= hk.LAST or not hk.south(day):
        return dict(out, status="休市", reason="南向休市或不在首期交易区间")
    if not stage or any(not isinstance(r, dict) or r.get("stage") == stage for r in prior):
        return dict(out, status="跳过", reason="非指定竞价窗口或该阶段已有回执")
    opening = stage in ("pre", "open")
    try:
        ticket = _ticket(previous, day, snap, prior, opening, clock)
        out["evidence"] = _evidence(snap, day, stage, clock)
        if stage in ("pre", "preclose"):
            why = ("按买入限价、费用及参考卖出汇率估算冻结款，等待开市竞价。"
                   if ticket["side"] == "buy" else "仅拟卖出已有一手，等待竞价成交证据。")
            return dict(out, **ticket, status="已拟单", reason=why)
        plan = _receipt(snap, day, "pre" if opening else "preclose", prior)
        if plan.get("status") != "已拟单" or plan["fills"] or any(plan.get(k) != v for k, v in ticket.items()):
            raise ValueError("前序拟单缺失或与原计划不符")
        out.update(ticket, reserved=0., status="未成交")
        fill = _print(snap, day, plan, opening)
        return dict(out, fills=[fill], reserved=ticket["reserved"], status="模拟成交待复核",
                    reason="竞价分笔与拟单匹配，盘后再核验交易状态、公司行动及结算汇率，尚未入账。")
    except ValueError as exc:
        out["reason"] = str(exc)
    except (KeyError, TypeError, AttributeError, ArithmeticError):
        out["reason"] = "账户、拟单或快照缺失或格式异常"
    return out


def restrict(snap: dict, receipts: list[dict]) -> dict:
    """盘后仅开放已在盘中撮合的方向和分笔。保留参考价供持仓风险复核。"""
    allowed = {k: deepcopy(v) for k, v in snap.items() if k in hk.STAGES and isinstance(v, dict)
               and isinstance(v.get("items"), dict) and all(isinstance(x, dict) for x in v["items"].values())}
    opened = None
    for before, after in (("pre", "open"), ("preclose", "close")):
        if after in allowed:
            allowed[after]["items"] = {}
        orders = allowed.get(before, {}).get("items", {})
        for item in orders.values():
            item.pop("buy", None)
            item.pop("sell", None)
        if not {"pre", before, after} <= allowed.keys():
            continue
        try:
            day = date.fromisoformat(snap["pre"]["day"])
            if not hk.FIRST <= day <= hk.LAST or not hk.south(day):
                continue
            _channel(snap["pre"], day)
            fill = _matched(snap, day, receipts, after == "open")
            code, side = fill["code"], fill["side"]
            origin = _receipt(snap, day, before, receipts)["origin"]
            if after == "open":
                if (side == "buy" and day > hk.LAST_ENTRY) or origin != ("held" if side == "sell" else "today"):
                    continue
                opened = fill
            elif (origin != ("today" if opened else "held")
                  or (opened and (opened["side"] != "buy" or opened["code"] != code))):
                continue
            orders[code][side] = snap[before]["items"][code][side]
            allowed[after]["items"][code] = deepcopy(snap[after]["items"][code])
        except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
            continue
    return allowed
