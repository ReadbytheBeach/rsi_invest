"""Read sealed daily records. Never submit, infer or change a trade."""
import csv
from datetime import date, timedelta
from io import StringIO
import json

import bj
import book
import hk
import ledger

MARKETS = {"main": ("沪深", 50000), "bj": ("北交所", 15000), "hk": ("港股通", 35000)}
STOCKS = {**{s: v[1] for s, v in book.NAMES.items()}, **bj.NAMES, **hk.NAMES}
MODELS = {"main": "产业图", "bj": "历史条件频率", "hk": "港股日内模型"}
MONEY = ledger._money


def market_state(row, key):
    return hk._prior(row["hk"]) if key == "hk" else row[key]


def ranking(row, key):
    if key == "main":
        return row.get("signals", {})
    return row[key].get("scores" if key == "hk" else "probabilities", {})


def signal(row, key):
    """Explain the decision available at that close, without consulting subsequent returns."""
    scores = ranking(row, key)
    if not scores:
        return "缺少可评分样本，未发出买入信号。"
    code = min(scores, key=lambda c: (-scores[c], c)) if key != "hk" else max(scores, key=scores.get)
    p = scores[code]
    result = f"{MODELS[key]}中{STOCKS[code]}上涨概率最高，为 {p:.2%}"
    threshold = (row[key].get("entry_rule") or {}).get("threshold", .50)
    result += f"，超过 {threshold:.0%} 门槛。" if p > threshold else f"，未超过 {threshold:.0%} 门槛。"
    return result + (explain(row, code) if key == "main" else "")


def trade_reason(key, trade, previous, entry):
    code, buy = trade["code"], trade["side"] == "buy"
    if key == "hk" and not buy:
        if entry["day"] == trade["day"]:
            return None, None, "日内策略要求当天平仓。收市竞价满足卖出条件。"
        return None, None, "上次未能确认平仓，优先卖出原持仓。本次竞价满足卖出条件。"
    prior = market_state(previous, key)
    if key == "hk":
        if prior.get("next") != trade["day"] or prior.get("target") != code:
            raise ValueError("缺少港股通事前计划")
        day = str(hk.session(date.fromisoformat((prior.get("entry_rule") or {}).get("day") or prior.get("report_day", previous["day"]))))
    else:
        day = trade["signal_day"]
        if prior["day"] != day:
            raise ValueError("无法匹配成交与封存信号日")
    if not buy and trade["day"] == bj.EXIT:
        return day, None, "已到试验最后交易日。按前一日封存的计划卖出，不再开仓。"
    p = ranking(previous, key).get(code)
    if buy:
        chosen = prior.get("pending") or {}
        if key != "hk" and chosen.get("code") != code:
            raise ValueError("成交标的与事前买入信号不一致")
        if p is None:
            p = chosen.get("probability")
        rule = prior.get("entry_rule") or {}
        threshold = rule.get("threshold", .50)
        if rule and (rule["blocked"] or rule["code"] != code or rule["probability"] != p):
            raise ValueError("原买入预案未通过风控或与成交不符")
        if p is None or p <= threshold:
            raise ValueError("缺少符合门槛的买入信号")
        when = "南向额度、名单、预算及开市竞价通过核验。" if key == "hk" else "竞价量足，开盘价低于买入限价。"
        reason = f"{day} 的{MODELS[key]}预测中，{STOCKS[code]}以 {p:.2%} 居首，超过 {threshold:.0%} 门槛。"
        return day, p, reason + (explain(previous, code) if key == "main" else "") + when
    new_target = prior.get("pending")
    if new_target:
        reason = f"信号转向{STOCKS[new_target['code']]}（{new_target['probability']:.2%}）。按换股规则先卖出原持仓。"
    else:
        reason = ("上期没有有效评分，按规则退出。" if not ranking(previous, key)
                  else "候选股均未超过 50% 持有门槛，按规则退出。")
    evidence = ""
    if trade.get("limit") is not None and trade["price"] > trade["limit"]:
        evidence = f"开盘价高于卖出限价 {trade['limit']:.2f} 元。"
    return day, p, f"{day} 收盘后，" + reason + evidence


def transactions(rows):
    """Match complete single-position lots. Repeated weekend states are not fills."""
    opened, log = {}, []
    for i, row in enumerate(rows):
        if i and row["day"] <= rows[i-1]["day"]:
            raise ValueError("账本日期重复或倒序")
        for key, (market, _) in MARKETS.items():
            for trade in row[key].get("trades", []):
                if trade["day"] != row["day"]:
                    continue
                buy, code = trade["side"] == "buy", trade["code"]
                if not i or trade["side"] not in ("buy", "sell") or buy == (key in opened):
                    raise ValueError("成交缺少前期记录或买卖顺序不符")
                entry = opened.get(key)
                if not buy and (entry["code"], entry["qty"]) != (code, trade["qty"]):
                    raise ValueError("卖出标的或数量无法配对")
                previous = rows[i-1]
                signal_day, probability, reason = trade_reason(key, trade, previous, entry)
                gross = trade["gross_cny" if key == "hk" else "gross"]
                flow = MONEY((-gross if buy else gross) - trade["fees"])
                basis = -flow if buy else -entry["cash_flow"]
                pnl = None if buy else MONEY(flow - basis)
                value = dict(day=row["day"], market=market, code=code, name=STOCKS[code],
                             side="买入" if buy else "卖出", qty=trade["qty"],
                             currency="HKD" if key == "hk" else "CNY",
                             price=trade["price_hkd" if key == "hk" else "price"],
                             auction="收市竞价" if trade.get("auction") == "close" else "开盘竞价",
                             limit=trade.get("limit"), fx=trade.get("fx", 1), gross=gross, fees=trade["fees"],
                             cash_flow=flow, entry_day=row["day"] if buy else entry["day"], basis=basis,
                             pnl=pnl, return_rate=None if buy else pnl / basis,
                             weight=basis / previous["state"]["equity"] if buy else None,
                             due=trade.get("due"), signal_day=signal_day, probability=probability, reason=reason)
                if buy:
                    rule = market_state(previous, key).get("entry_rule") or {}
                    value["threshold"] = rule.get("threshold", .5)
                    value["brief"] = (f"上涨概率 {probability:.2%} 居首，超过 {value['threshold']:.0%} 门槛，"
                                      + ("南向竞价通过。" if key == "hk" else "开盘价低于限价。"))
                else:
                    value["threshold"] = None
                    value["brief"] = reason.removeprefix(f"{signal_day} ").split("。", 1)[0] + "。"
                log.append(value)
                if buy:
                    opened[key] = value
                else:
                    del opened[key]
    return log, opened


def order_text(order, total):
    side = "买入" if order["side"] == "buy" else "卖出"
    name = STOCKS[order["code"]]
    price = order["limit"]
    text = f"拟{side}{name} {order['code']}，{order['qty']} 股，限价 {price:.2f} 元。"
    if order["side"] == "buy":
        t = ledger._trade(None, order["code"], "buy", order["qty"], price, order["day"])
        budget = MONEY(t["gross"] + t["fees"])
        text += f"含费预算 {budget:,.2f} 元，占组合 {budget / total:.2%}。"
    return text


def veto(state):
    rule = state.get("entry_rule") or {}
    if not rule.get("blocked"):
        return ""
    stock = STOCKS[rule["code"]]
    odds = f"预测 {rule['probability']:.2%}，" if rule["probability"] is not None else ""
    return f"{stock}{odds}须高于 {rule['threshold']:.0%}。{rule['reason']}。"


def next_plan(row, key, state):
    if row["day"] >= bj.EXIT:
        return "本期停止交易。"
    if key == "bj" and state.get("paused"):
        return "暂停期间不下单，预留现金不转入其他市场。"
    if veto(state):
        return veto(state)
    if key == "hk":
        if (state["position"] or {}).get("review"):
            return "持仓待核验，暂停交易。"
        if state["position"]:
            return "优先核验原持仓卖出，不新增买入。"
        code = state.get("target")
        if code:
            return (f"{state['next']} 候选{STOCKS[code]}，上涨概率 {state['scores'][code]:.2%}，"
                    f"一手 {hk.LOTS[code]} 股，须核验通道和可用资金。")
        return "未安排新买入。"
    if state.get("unverified") or (key == "main" and row.get("status")):
        return "暂停委托，等待行情或持仓核验。"
    order = state.get("order")
    if order:
        text = order_text(order, row["state"]["equity"])
        if state["day"] == row["day"] and order["side"] == "buy":
            text += signal(row, key)
        if order["side"] == "sell":
            text += ("按期末退出规则执行。" if state["day"] == bj.STOP_BUYS else signal(row, key))
        return text
    if state["position"] and state.get("pending"):
        return "信号与持仓一致，继续持有。"
    return "无新委托。"


def decision(row, previous, key, state, deals, opening):
    if opening:
        return signal(row, key)
    if deals:
        return "".join(t["reason"] for t in deals)
    if key == "bj" and state.get("paused"):
        if state.get("unverified"):
            return "北交所暂停模拟交易，原持仓或余额待核验。"
        return "北交所暂停模拟交易，停止选股。"
    if key == "main" and row.get("status"):
        return row["status"]
    day = date.fromisoformat(row["day"])
    if not (hk.south(day) if key == "hk" else bj._session(day)):
        return "休市，未执行新交易。"
    if state.get("report_day" if key == "hk" else "day") != row["day"]:
        return "本日信息未核实，保留原账面数据。"
    if not previous:
        return "缺上期计划，未模拟成交。"
    prior = market_state(previous, key)
    if veto(prior):
        return "上期未开仓。" + veto(prior)
    if (row.get("intraday") and (prior.get("order") or prior.get("target") or
                                (key == "hk" and prior.get("position")))):
        audit = row["intraday"][key]
        if not audit["fills"]:
            events = audit["events"][:2]
            if events:
                reason = next((e["reason"] for e in events if e["status"] in ("未申报", "未撮合", "未成交", "无委托", "待核验")), "")
                if reason:
                    return "未成交。" + reason
            return "缺少完整的盘中申报与撮合回执，不补单。"
    if key == "hk":
        if prior.get("target") or prior["position"]:
            return " ".join(state.get("notes", [])) or "南向计划未满足执行条件。"
        return "上期无买入预案。" + signal(previous, key)
    if prior.get("order") or (row["day"] == str(hk.FIRST) and key == "main"):
        code = (prior.get("order") or prior.get("pending") or {}).get("code")
        if not code:
            return "上期没有可执行的委托。"
        if prior["day"] != bj._asof(day - timedelta(days=1)):
            return "交易日记录有缺口，原计划已失效。"
        if code not in row.get("auction_checked", []):
            return f"{STOCKS[code]}缺少有效开盘竞价快照，未记成交。"
        return f"{STOCKS[code]}预案未成交。" + (" ".join(state["notes"]) or "竞价或执行条件未通过。")
    if prior["position"]:
        return "上期没有卖出委托，原持仓保留。"
    if row["day"] >= bj.EXIT:
        return "期末停止开仓，未执行买入。"
    return "上期无有效委托。" + signal(previous, key) + "".join(prior.get("notes", []))


def build(row, history, *, opening=False):
    """Consolidate the three funded markets. The shadow model never enters this view."""
    previous = history[-1] if history else None
    log, opened = transactions(history + [row])
    day = row["day"]
    if opening:
        if history or log or day != "2026-12-27":
            raise ValueError("盘前快照只接受首期原始空仓记录")
        first = json.loads((book.HERE / "first_orders.json").read_bytes())
        day = first["session"]
        order = first["main"]
        ref = {order["code"]: {"close":order["reference"]}}
        if ledger.prepare(row["main"], ref) != order or day != str(hk.FIRST):
            raise ValueError("盘前计划与期初信号不一致")
    deals = [t for t in log if t["day"] == day]
    equity = row["state"]["equity"]
    markets = []
    for key, (name, capital) in MARKETS.items():
        state = market_state(row, key)
        if opening and key == "main":
            state = dict(state, order=order)
        pos, entry = state["position"], opened.get(key)
        if bool(pos) != bool(entry) or (pos and (pos["code"],pos["qty"]) != (entry["code"],entry["qty"])):
            raise ValueError("当前持仓与逐笔流水不符")
        basis = entry["basis"] if entry else 0
        held, position = 0, "空仓"
        if pos:
            held = MONEY(pos["mark"] if key == "hk" else pos["mark"] * pos["qty"])
            position = (f"{STOCKS[pos['code']]} {pos['code']} · {pos['qty']} 股 · 含费成本 {basis:,.2f} 元 · "
                        f"市值 {held:,.2f} 元 · 占组合 {held/equity:.2%} · 浮盈亏 {held-basis:+,.2f} 元")
        unsettled = state.get("unsettled", [])
        pending = MONEY(sum(u["recognized"] for u in unsettled))
        deferred = MONEY(sum(u["amount"] - u["recognized"] for u in unsettled))
        available = state.get("available", state["cash"])
        paused = key == "bj" and state.get("paused")
        if paused and not pos:
            position = f"空仓 · 预留现金 {available:,.2f} 元"
        if MONEY(available + held + pending) != state["equity"]:
            raise ValueError("市场权益与资金构成不平")
        old = market_state(previous, key)["equity"] if previous else capital
        net, floating = MONEY(state["equity"] - capital), MONEY(held - basis)
        booked = MONEY(net - floating)
        fees = state["fees" if key == "hk" else "total_fees"]
        fills = [t for t in log if t["market"] == name]
        other_fee = MONEY(fees - sum(t["fees"] for t in fills))
        if (len(fills) != state["trade_count"] or other_fee < 0 or (key != "hk" and other_fee)
                or MONEY(sum(t["pnl"] or 0 for t in fills) - deferred - other_fee) != booked):
            raise ValueError("成交、费用与已入账盈亏无法勾稽")
        today = [t for t in deals if t["market"] == name]
        stale = bool(state.get("unverified") or (key == "main" and row.get("status")))
        markets.append(dict(name=name, capital=capital, equity=state["equity"], weight=state["equity"]/equity,
                            held=held, held_weight=held/equity, available=available, pending_value=pending,
                            deferred=deferred, day_pnl=MONEY(state["equity"] - old), net_pnl=net,
                            realized=booked, unrealized=floating, position=position, fees=fees, other_fee=other_fee,
                            trade_count=state["trade_count"], stale=stale,
                            reason=decision(row, previous, key, state, today, opening),
                            plan=next_plan(row, key, state)))
        if paused:
            markets[-1]["paused"] = True
    totals = {k: MONEY(sum(m[k] for m in markets)) for k in
              ("equity", "available", "held", "pending_value", "deferred", "day_pnl", "net_pnl",
               "realized", "unrealized", "fees", "other_fee")}
    if (totals["equity"] != equity or len(log) != row["state"]["trade_count"]
            or totals["fees"] != row["state"]["total_fees"]):
        raise ValueError("分市场账本与组合不符")
    snapshot = dict(day=day, phase="盘前快照" if opening else "盘后账本", **totals,
                    trade_count=len(log), stale=any(m["stale"] for m in markets), trades=deals, markets=markets)
    return snapshot, log


def sensitivity(day, scores, closes, models):
    """Change one input stock's three returns at a time, keeping fitted weights fixed."""
    import run
    if not scores:
        return None
    code = min(scores, key=lambda s: (-scores[s], s))
    model = models[code]
    x = run.features(run.changes(closes[-4:]), model["inputs"])
    p = round(float(run.predict(model, x)[0]), 12)
    if abs(p - scores[code]) > 1e-10:
        raise ValueError("无法用同日数据复算已封存的概率")
    alternatives = {}
    for i, source in enumerate(model["inputs"]):
        alt = x.copy()
        cols = slice(3*i, 3*i + 3)
        alt[0, cols] = model["mean"][cols]
        alternatives[source] = round(float(run.predict(model, alt)[0]), 12)
    source = max(alternatives, key=lambda s: abs(alternatives[s] - p))
    return dict(day=day, code=code, probability=scores[code], most_sensitive=source, alternatives=alternatives)


def explain(row, code):
    test = row.get("sensitivity")
    if not test and row.get("day") == "2026-12-27":
        archive = book.HERE.parents[1]/"reports/2026-12-28-preopen.json"
        if archive.is_file():
            test = json.loads(archive.read_bytes()).get("sensitivity")
    if (not test or test["day"] != row["main"]["day"] or test["code"] != code
            or test["probability"] != row["signals"].get(code)):
        return ""
    s = test["most_sensitive"]
    p = test["alternatives"][s]
    return (f"只把{STOCKS[s]}近三日涨跌幅换成训练均值，{STOCKS[code]}的预测变为 {p:.2%}。"
            "这是模型敏感性检验，不代表因果关系。")


def trade_csv(log):
    fields = {
        "day":"交易日", "auction":"时段", "market":"市场", "code":"代码", "name":"股票",
        "side":"方向", "qty":"股数", "price":"成交价", "currency":"报价币种", "limit":"限价",
        "fx":"折算汇率", "gross":"人民币成交额", "fees":"本笔费用含滑点", "cash_flow":"含费收支",
        "entry_day":"买入日", "basis":"买入含费成本", "pnl":"卖出配对净盈亏", "return_rate":"配对净收益率",
        "weight":"买入成本占上期组合权益", "due":"港股交收日", "signal_day":"信号日",
        "probability":"该股原信号概率", "threshold":"原买入门槛", "brief":"一句话理由", "reason":"执行理由"
    }
    data = StringIO()
    writer = csv.writer(data, lineterminator="\n")
    writer.writerow(fields.values())
    for t in log:
        writer.writerow(t[key] for key in fields)
    return data.getvalue()


def markdown(p, image, csv_path=None):
    lines = ["## 资金、持仓与盈亏", "", f"![三市场资金占比与净盈亏]({image})", "",
             "| 市场 | 权益占比 | 持仓占组合 | 当日净盈亏 | 累计已入账 | 持仓浮盈亏 | 累计净盈亏 |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for m in p["markets"]:
        suffix = "（待核）" if m["stale"] else ""
        if m.get("paused"):
            suffix = "（暂停）" + suffix
        lines.append(f"| {m['name']}{suffix} | {m['weight']:.2%} | {m['held_weight']:.2%} | "
                     f"{m['day_pnl']:+,.2f} | {m['realized']:+,.2f} | {m['unrealized']:+,.2f} | {m['net_pnl']:+,.2f} |")
    lines += [f"| **合计** | 100.00% | {p['held']/p['equity']:.2%} | {p['day_pnl']:+,.2f} | "
              f"{p['realized']:+,.2f} | {p['unrealized']:+,.2f} | **{p['net_pnl']:+,.2f}** |", "",
              "金额单位为人民币元。持仓成本已含买入费用，组合盈亏已扣模拟成本。"
              "持仓占比以组合当前权益为分母，未成交预案不占仓位。"]
    if p["pending_value"] or p["deferred"] or p["other_fee"]:
        lines += ["", f"港股通待收卖款 {p['pending_value']+p['deferred']:,.2f} 元，"
                  f"其中 {p['pending_value']:,.2f} 元已计入权益，另有利润 {p['deferred']:,.2f} 元待确认。"
                  f"累计持股组合费 {p['other_fee']:.2f} 元已扣除。"]
    if p["stale"]:
        lines += ["", "待核市场可能沿用最近估值或存在未交收款，所列盈亏为暂估。"]
    lines += ["", f"## 当日模拟成交 · {len(p['trades'])} 笔", ""]
    if p["trades"]:
        lines += ["| 市场与证券 | 时段与方向 | 股数 | 成交价 | 成交额（元） | 费用（元） | 含费收支（元） | 配对净盈亏（元） |",
                  "|---|---|---:|---:|---:|---:|---:|---:|"]
        for t in p["trades"]:
            price = f"{t['price']:.3f} 港元" if t["currency"] == "HKD" else f"{t['price']:.2f} 元"
            pnl = f"{t['pnl']:+,.2f}（{t['return_rate']:+.2%}）" if t["pnl"] is not None else "—"
            lines.append(f"| {t['market']} · {t['name']} {t['code']} | {t['auction']} {t['side']} | {t['qty']} | "
                         f"{price} | {t['gross']:,.2f} | {t['fees']:,.2f} | {t['cash_flow']:+,.2f} | {pnl} |")
        lines.append("")
        for t in p["trades"]:
            if t["weight"] is not None:
                detail = f"含费买入占上期组合权益 {t['weight']:.2%}。"
            else:
                detail = f"对应 {t['entry_day']} 买入，含费成本 {t['basis']:,.2f} 元。"
            if t["due"]:
                detail += f"汇兑比率 {t['fx']:.5f}，预定 {t['due']} 交收。卖出正收益待交收后确认。"
            lines.append(f"- **{t['side']}{t['name']}**　{t['reason']}{detail}")
    else:
        lines.append("盘前尚无成交。以下预案须等待竞价核验。" if p["phase"] == "盘前快照" else "今日无已确认的模拟成交。")
    if csv_path:
        lines.extend(["", f"[下载本期截至当日的成交明细 CSV]({csv_path}) · 共 {p['trade_count']} 笔，含信号日期、成交理由与配对成本。"])
    lines += ["", "## 交易理由与计划", "", "| 市场 | 持仓 | 本次决策依据 | 待执行计划 |", "|---|---|---|---|"]
    for m in p["markets"]:
        notes = m["reason"] if not any(t["market"] == m["name"] for t in p["trades"]) else "见上方逐笔理由。"
        lines.append(f"| {m['name']} | {m['position']} | {notes} | {m['plan']} |")
    mainland = "沪深" if any(m.get("paused") for m in p["markets"]) else "沪深和北交所"
    lines += ["", f"{mainland}预测下一交易日开盘至再下一交易日开盘的方向，港股模型预测下一香港交易日开盘至收盘的方向。"
              "概率不含交易成本。仅统计三个资金账户，个股对照和历史回放均不计入。", ""]
    return "\n".join(lines)
