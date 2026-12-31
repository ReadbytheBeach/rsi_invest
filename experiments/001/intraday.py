"""按交易时钟执行纸面委托。每阶段只写一次，收盘后不得新增撮合。"""
from datetime import date, datetime, timedelta
import json
import math
from urllib.request import Request, urlopen

import auction
import bj
import fetch
import hk
import ledger
import portfolio

START = "2026-12-29"
DOMESTIC = ("main", "own", "bj")
STAGES = ("submit", "open")
PAUSE_REASON = "北交所暂停交易，仅保留现金。"


def _paused(key, day):
    return key == "bj" and bj.paused(day)


def active(d):
    return START <= str(d) <= bj.EXIT and (bj._session(d) or hk.south(d))


def phase(now):
    d, t = now.date(), now.strftime("%H%M")
    if not active(d):
        return "休市"
    north, south = bj._session(d), hk.south(d)
    if t < "0900":
        return "盘前计划"
    if t < "0915":
        return "盘前申报" if south else "盘前计划"
    if t < "0930":
        return "开盘竞价"
    if south and d == hk.HALF and "1200" <= t < "1210":
        return "收盘竞价"
    if "1130" <= t < "1300" and (not south or t >= "1200"):
        return "午间休市"
    if north and "1457" <= t < "1500" or south and d != hk.HALF and "1600" <= t < "1610":
        return "收盘竞价"
    if t < ("1600" if south and d != hk.HALF else "1500"):
        return "盘中跟踪"
    return "等待对账"


def trading(key, now):
    d, t = now.date(), now.strftime("%H%M")
    if _paused(key, d):
        return False
    if key == "hk":
        return hk.south(d) and ("0930" <= t < "1200" or d != hk.HALF and "1300" <= t < "1600")
    return bj._session(d) and ("0930" <= t < "1130" or "1300" <= t < "1457")


def _prior(state, key, d):
    """只依据前一交易日封存的计划。绝不从最新评分临时推演委托。"""
    if _paused(key, d):
        return None, PAUSE_REASON
    order, pos = state.get("order"), state.get("position")
    if not bj._session(d):
        return None, "境内休市。"
    if state.get("action_hold") or state.get("unverified"):
        return None, "上期持仓或行情待核验。"
    if state.get("day") != bj._asof(d - timedelta(days=1)):
        return None, "缺上一个交易日的有效记录，旧指令作废。"
    if not order:
        return None, portfolio.veto(state) or ("本次继续持有。" if pos else "上期没有有效委托。")
    side, code = order["side"], order["code"]
    limits = bj.LIMITS if key == "bj" else ledger.LIMITS
    if (side not in ("buy", "sell") or order["day"] != state["day"]
            or type(order["qty"]) is not int or code not in limits
            or ledger.prepare(state, {code: {"close": order["reference"]}}, limits) != order):
        return None, "委托与原信号、预算或持仓不一致。"
    if side == "buy":
        rule = state.get("entry_rule") or {}
        pending = state.get("pending") or {}
        if (pos or str(d) >= bj.EXIT or rule.get("blocked") or rule.get("code") != code
                or rule.get("day") != state["day"] or pending.get("day") != state["day"]
                or rule.get("probability") != pending.get("probability")
                or not 0 <= rule["threshold"] < rule["probability"] <= 1):
            return None, "买入条件未通过或已到期末退出日。"
        why = f"沿用上期信号 {rule['probability']:.2%}，超过 {rule['threshold']:.0%} 门槛。"
    else:
        if not pos or not pos.get("day") or pos["day"] >= str(d) or pos["code"] != code:
            return None, "没有可卖的隔夜持仓。"
        why = "按前一交易日的退出计划，整笔卖出隔夜持仓。"
    return order, why


def submit(state, key, now):
    order, reason = _prior(state, key, now.date())
    accepted = bool(order and "0915" <= now.strftime("%H%M") < "0920")
    if order and not accepted:
        reason = "已错过模拟申报窗口。"
    record = dict(day=str(now.date()), stage="submit", time=now.strftime("%H:%M:%S"),
                  status="模拟已申报" if accepted else "未申报", reason=reason,
                  accepted=accepted, order=order, fills=[], reserved=0)
    if _paused(key, now.date()):
        record["status"] = "暂停交易"
    if order:
        record.update({k: order[k] for k in ("side", "code", "qty", "limit")})
        if accepted and order["side"] == "buy":
            trial = ledger._trade(None, order["code"], "buy", order["qty"], order["limit"], order["day"])
            record["reserved"] = ledger._money(trial["gross"] + trial["fees"])
    return record


def dual(cache, day, now):
    """只认可两个定时采集批次。不能在盘中借用将来的文件或其他批次的量。"""
    batches = {"0926": {}, "0928": {}}
    for path in sorted((cache/"auction"/day).glob("??????.txt")):
        slot = path.stem[:4]
        if slot not in batches:
            continue
        captured = datetime.strptime(day+path.stem, "%Y-%m-%d%H%M%S").replace(tzinfo=fetch.CN)
        if captured <= now:
            for code, q in auction.parse(path.read_bytes(), captured).items():
                batches[slot].setdefault(code, []).append(q)
    first, second = batches.values()
    result = {}
    for code in first.keys() & second.keys():
        quotes = first[code] + second[code]
        ref = quotes[0]
        if (max(q["timestamp"] for q in first[code]) < min(q["timestamp"] for q in second[code])
                and all(all(x[k] == ref[k] for k in ("open", "upper", "lower", "prev_close", "volume"))
                        for x in quotes)):
            result[code] = ref
    return result


def match(state, key, now, submitted, quotes):
    day = str(now.date())
    record = dict(day=day, stage="open", time=now.strftime("%H:%M:%S"),
                  status="未撮合", reason="没有按时封存的模拟委托。", fills=[])
    if _paused(key, day):
        return dict(record, status="暂停交易", reason=PAUSE_REASON)
    if not ("0928" <= now.strftime("%H%M") < "0930") or not submitted:
        return record
    submitted_at = datetime.fromisoformat(day+"T"+submitted["time"]).replace(tzinfo=fetch.CN)
    if submitted != submit(state, key, submitted_at) or not submitted["accepted"]:
        return dict(record, reason=submitted.get("reason", record["reason"]) if not submitted.get("accepted")
                    else "原指令与提交记录不一致。")
    order = submitted["order"]
    code, side, qty = order["code"], order["side"], order["qty"]
    record.update(code=code, side=side, qty=qty, limit=order["limit"])
    q = quotes.get(code)
    if not q or q.get("day") != day:
        return dict(record, reason="两次竞价快照不齐或互相冲突。")
    if q["prev_close"] != order["reference"]:
        return dict(record, reason="竞价参考价发生变化，等待公司行动核验。")
    if q["volume"] < qty:
        return dict(record, reason="竞价成交量不足以支持整笔模拟。")
    limits = bj.LIMITS if key == "bj" else ledger.LIMITS
    trade = ledger._fill(order, day, dict(q, auction=q), limits, False)
    if not trade:
        return dict(record, reason="开盘价未严格优于委托限价或触及涨跌停，无法确认成交。")
    return dict(record, status="模拟已撮合", reason="两次竞价记录一致，量价符合委托，待盘后对账。",
                fills=[trade], evidence=q, cash_after=ledger._money(
                    state["cash"] + (1 if side == "sell" else -1) * trade["gross"] - trade["fees"]))


def read(cache, day, key):
    stages = hk.STAGES if key == "hk" else STAGES
    records = []
    for stage in stages:
        path = cache/"intraday"/day/f"{key}-{stage}.json"
        if path.exists():
            try:
                item = json.loads(path.read_bytes())
                clock = datetime.strptime(item["time"], "%H:%M:%S")
                if (item["day"] != day or item["stage"] != stage or not isinstance(item["status"], str)
                        or not isinstance(item["reason"], str) or not isinstance(item["fills"], list)
                        or len(item["fills"]) > 1 or clock.strftime("%H:%M:%S") != item["time"]):
                    raise ValueError("回执格式不符")
                for fill in item["fills"]:
                    if (stage not in ("open", "close") or fill["code"] not in portfolio.STOCKS
                            or fill["side"] not in ("buy", "sell") or type(fill["qty"]) is not int
                            or fill["qty"] <= 0 or not hk._positive(fill["price"])):
                        raise ValueError("成交格式不符")
                records.append(item)
            except (OSError, ValueError, TypeError, KeyError, IndexError):
                return [dict(day=day, stage=stage, time="", status="待核验", fills=[],
                             reason="盘中回执不完整，暂停该账户核算。", invalid=True)]
    return records


def record_once(cache, key, item):
    """仅由持有当日锁的时钟任务调用。"""
    folder = cache/"intraday"/item["day"]
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest = folder/f"{key}-{item['stage']}.json"
    if not dest.exists():
        fetch.atomic(dest, json.dumps(item, ensure_ascii=False, allow_nan=False).encode())


def execute(cache, row, now):
    """实时时钟入口。没有接收历史日期或指定价格的命令行选项。"""
    now = now.astimezone(fetch.CN)
    d, t = now.date(), now.strftime("%H%M")
    if not active(d) or row["day"] != str(d - timedelta(days=1)):
        return
    day = str(d)
    if bj._session(d) and ("0915" <= t < "0920" or "0928" <= t < "0930"):
        stage = "submit" if t < "0920" else "open"
        quotes = dual(cache, day, now) if stage == "open" else {}
        for key in DOMESTIC:
            if _paused(key, d):
                continue
            prior = read(cache, day, key)
            if any(r.get("invalid") or r["stage"] == stage for r in prior):
                continue
            if stage == "submit":
                item = submit(row[key], key, now)
            else:
                if t == "0928" and not any((cache/"auction"/day).glob("0928??.txt")):
                    continue
                item = match(row[key], key, now, prior[0] if prior else None, quotes)
            record_once(cache, key, item)
    if hk.south(d):
        import intraday_hk
        for stage in hk.STAGES:
            if not hk._window(d, stage, now.strftime("%H:%M:%S")):
                continue
            prior = read(cache, day, "hk")
            if any(r.get("invalid") or r["stage"] == stage for r in prior):
                continue
            try:
                snap = hk._evidence(cache/"observations"/"hk", d)
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if stage not in snap:
                continue
            item = intraday_hk.evaluate(hk._prior(row["hk"]), now, snap, prior)
            if item["stage"] != stage or item["day"] != day:
                raise ValueError("港股通模拟时段不符")
            record_once(cache, "hk", item)


def approved(cache, day, key, state):
    """按当时的时间戳重放封存证据。只允许完全相符的盘中成交参与日终结算。"""
    if _paused(key, day):
        return False
    receipts = read(cache, day, key)
    if [r["stage"] for r in receipts] != list(STAGES) or any(r.get("invalid") for r in receipts):
        return False
    before, after = receipts
    when = datetime.fromisoformat(day+"T"+after["time"]).replace(tzinfo=fetch.CN)
    return bool(after["fills"] and after == match(state, key, when, before, dual(cache, day, when)))


def gate(cache, day, key, state):
    if _paused(key, day):
        return dict(state, order=None, pending=None)
    if day < START or not state.get("order") or not bj._session(date.fromisoformat(day)):
        return state
    try:
        if approved(cache, day, key, state):
            return state
    except (ValueError, TypeError, KeyError, OSError, IndexError):
        pass
    return dict(state, order=None)


def _plan(row, key, d):
    if _paused(key, d):
        return dict(status="暂停交易", reason=PAUSE_REASON)
    state = row[key]
    if key == "hk":
        pos = state.get("position")
        code = (pos or {}).get("code") or (state.get("target") if state.get("next") == str(d) else None)
        if not hk.south(d):
            return dict(status="休市", reason="当日不提供南向交易。")
        if code:
            return dict(code=code, qty=hk.LOTS[code], side="sell" if pos else "buy",
                        status="待申报", reason="按上期计划核验通道、交易资格、参考价与资金。")
        return dict(status="无委托", reason=portfolio.veto(state) or "上期未安排新买入。")
    order, reason = _prior(state, key, d)
    pos = state.get("position")
    return dict(order or {}, code=(order or pos or {}).get("code", ""),
                status="待申报" if order else "无委托", reason=reason)


def quote_map(raw, now):
    prices = {}
    tickers = {**auction.TICKERS, **{"hk0"+c[:4]: c for c in hk.NAMES}}
    for line in raw.decode("gb18030", errors="replace").splitlines():
        vendor, _, data = line.partition('="')
        symbol = vendor.removeprefix("v_")
        code = tickers.get(symbol)
        if not code:
            continue
        values = data.split("~")
        try:
            stamp = datetime.strptime(values[30], "%Y/%m/%d %H:%M:%S" if code in hk.NAMES else
                                      "%Y%m%d%H%M%S").replace(tzinfo=fetch.CN)
            price = float(values[3])
            if (symbol[2:] == values[2] and 0 <= (now-stamp).total_seconds() <= 180
                    and stamp.date() == now.date() and math.isfinite(price) and price > 0
                    and trading("hk" if code in hk.NAMES else "bj" if code in bj.NAMES else "main", stamp)):
                prices[code] = (price, stamp.strftime("%H:%M:%S"))
        except (IndexError, ValueError):
            continue
    return prices


def quotes(codes, now):
    tickers = [s for s, c in auction.TICKERS.items() if c in codes]
    tickers.extend("hk0"+c[:4] for c in hk.NAMES if c in codes)
    if not tickers:
        return {}
    url = "https://qt.gtimg.cn/q=" + ",".join(tickers)
    try:
        with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=6) as r:
            return quote_map(r.read(128000), datetime.now(fetch.CN))
    except Exception:
        return {}


def _opening_feedback(cache, day, receipts):
    import intraday_hk
    path = cache / "observations" / "hk" / "auctions" / str(day) / "open.json"
    try:
        return intraday_hk.opening_feedback(day, json.loads(path.read_bytes()), receipts)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return intraday_hk.opening_feedback(day, {}, receipts)


def view(cache, previous, now, *, preview=None, final=None, source=quotes):
    d = date.fromisoformat(final["day"]) if final else preview or now.date()
    day = str(d)
    markets, costs, watch = [], {}, set()
    for key, (name, _) in portfolio.MARKETS.items():
        prior = [] if preview else read(cache, day, key)
        current = prior[-1] if prior else {}
        if _paused(key, d):
            markets.append(dict(name=name, code="", stock="", side="", qty=0, limit=None,
                                time=current.get("time", ""), status="暂停交易", reason=PAUSE_REASON,
                                fills=[], mark=None, quote_time="", pnl=None))
            continue
        plan = _plan(previous, key, d) if previous else {}
        code = current.get("code") or plan.get("code") or ""
        item = dict(name=name, code=code, stock=portfolio.STOCKS.get(code, ""),
                    side=current.get("side", plan.get("side", "")), qty=current.get("qty", plan.get("qty", 0)),
                    limit=current.get("limit", plan.get("limit")), time=current.get("time", ""),
                    status=current.get("status", plan.get("status", "暂停")),
                    reason=current.get("reason", plan.get("reason", "缺少前日封存记录。")),
                    fills=[], mark=None, quote_time="", pnl=None)
        pos = previous[key].get("position") if previous else None
        if pos:
            costs[key] = (pos["price"], pos["qty"])
        for receipt in prior:
            for fill in receipt["fills"]:
                item["fills"].append(dict(fill, time=receipt["time"]))
                if fill["side"] == "sell":
                    costs.pop(key, None)
                else:
                    costs[key] = (fill["price"], fill["qty"])
        if not preview and not final:
            if key == "hk" and hk.south(d) and now.strftime("%H%M") >= "0926":
                item["opening"] = _opening_feedback(cache, d, prior)
            if key == "hk" and current:
                import intraday_hk
                item["reason"] = intraday_hk.display_reason(cache, current)
            cutoff = "0930"
            if current.get("stage") in ("pre","submit") and now.strftime("%H%M") >= cutoff:
                item.update(status="未确认", reason="缺开盘撮合回执，不补单。")
            if code and trading(key, now):
                watch.add(code)
            if not prior and (now.strftime("%H%M") >= ("0915" if key == "hk" else "0920")):
                item.update(status="未申报", reason="未取得按时申报记录。")
        if final:
            done = [t for t in final[key].get("trades", []) if t["day"] == day]
            item.update(status=f"已入账 {len(done)} 笔", reason=final["intraday"][key]["result"])
        markets.append(item)
    prices = source(watch, now) if watch else {}
    for key, item in zip(portfolio.MARKETS, markets):
        if item["code"] in prices:
            item["mark"], item["quote_time"] = prices[item["code"]]
            if key in costs:
                price, qty = costs[key]
                item["pnl"] = ledger._money((item["mark"] - price)*qty)
    return dict(day=day, updated=now.strftime("%Y-%m-%d %H:%M:%S"),
                phase="盘前计划" if preview else "盘后已核对" if final else phase(now),
                markets=markets, reconciled=bool(final))


def reconciliation(cache, row):
    """把分阶段处理结果与最终账本逐笔对照。公开摘要不带原始行情。"""
    day = row["day"]
    audit = {}
    for key in portfolio.MARKETS:
        try:
            receipts = read(cache, day, key)
        except (OSError, ValueError, TypeError, KeyError):
            receipts = []
        times = [dict(time=r["time"], stage=r["stage"], status=r["status"], reason=r["reason"],
                      code=r.get("code", ""), side=r.get("side", ""), qty=r.get("qty", 0),
                      limit=r.get("limit")) for r in receipts]
        found = [dict(code=t["code"], side=t["side"], qty=t["qty"], price=t["price"],
                      time=r["time"]) for r in receipts for t in r["fills"]]
        posted = [t for t in row[key].get("trades", []) if t["day"] == day]
        if _paused(key, day):
            if posted:
                raise ValueError("北交所暂停期间不得入账交易")
            note = "发现异常撮合回执，不予入账。" if found else ""
            audit[key] = dict(events=times, fills=[], confirmed=0, result=PAUSE_REASON + note)
            continue
        confirmed = [(t["code"], t["side"], t["qty"], t.get("price_hkd", t.get("price"))) for t in posted]
        simulated = [(t["code"], t["side"], t["qty"], t["price"]) for t in found]
        if any(fill not in simulated for fill in confirmed) or len(confirmed) > len(simulated):
            raise ValueError("盘后账本出现缺少盘中回执的交易")
        d = date.fromisoformat(day)
        if not (hk.south(d) if key == "hk" else bj._session(d)):
            result = "休市。"
        elif not times or any(r.get("invalid") for r in receipts):
            result = "缺少有效盘中回执，未补单。"
        elif len(confirmed) != len(simulated):
            result = "盘中撮合未全部通过日终复核，未确认部分不入账。"
        elif not found:
            result = "盘中未撮合。"
        else:
            result = "盘中模拟成交与日终账本一致。"
        audit[key] = dict(events=times, fills=found, confirmed=len(confirmed), result=result)
        if key == "hk" and hk.south(d):
            audit[key]["opening"] = _opening_feedback(cache, d, receipts)
    return audit


def markdown(row):
    lines = ["## 交易时段执行与盘后核对", "",
             "| 市场 | 盘中记录（北京时间） | 模拟撮合 | 日终入账 | 核对结果 |", "|---|---|---:|---:|---|"]
    for key, (name, _) in portfolio.MARKETS.items():
        result = row["intraday"][key]
        log = " · ".join(e["time"]+" "+e["status"] for e in result["events"]) or "—"
        lines.append(f"| {name} | {log} | {len(result['fills'])} 笔 | {result['confirmed']} 笔 | {result['result']} |")
    opening = row["intraday"]["hk"].get("opening", [])
    if opening:
        lines += ["", "### 港股通开市采集与模拟撮合", "",
                  "| 股票 | 报价 | 分笔 | 重试次数 | 竞价数据核验 | 开市回执 |",
                  "|---|---|---|---:|---|---|"]
        for item in opening:
            count = item["retries"] if item["retries"] is not None else "未记录"
            check = "通过" if item["verified"] else "未通过"
            if item["quote"] == "未记录" and item["connection"] in ("连接中断", "请求超时"):
                check += "（" + item["connection"] + "）"
            lines.append(f"| {hk.NAMES[item['code']]} | {item['quote']} | {item['ticks']} | "
                         f"{count} | {check} | {item['status']} |")
        lines += ["", "报价和分笔列显示最后一次采集结果。开市回执记录盘中判断，日终入账见上表。"]
    for key, (name, _) in portfolio.MARKETS.items():
        seen = set()
        for e in row["intraday"][key]["events"]:
            if e["reason"] and e["reason"] not in seen:
                seen.add(e["reason"])
                lines.append(f"\n{name} {e['time']}　{e['reason']}")
    for code, note in row.get("open_checks", {}).items():
        lines.append(f"\n{portfolio.STOCKS[code]}　{note}")
    return "\n".join(lines)+"\n"
