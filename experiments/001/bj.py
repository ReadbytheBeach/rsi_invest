"""独立北交所账户。收盘产生计划，最早下个交易日开盘模拟成交。"""

import json
from datetime import date, timedelta
from http.client import HTTPException
from math import isfinite
from pathlib import Path
from urllib.request import Request, urlopen

import ledger
from fetch import atomic

NAMES = {"920593.BJ": "鼎智科技", "920185.BJ": "贝特瑞"}
LIMITS = dict.fromkeys(NAMES, 30)
CAPITAL = 15000.0
STOP_BUYS = "2027-02-25"  # 本日收盘后停止下达买入计划。
EXIT = "2027-02-26"
FINAL = "2027-02-28"
CLOSED = {
    2026: [(101, 103), (215, 223), (404, 406), (501, 505), (619, 621), (925, 927), (1001, 1007)],
    2027: [(101, 103), (205, 213), (403, 405), (501, 505), (609, 609), (915, 915), (1001, 1007)],
}


def _session(d):
    return d.weekday() < 5 and not any(a <= d.month * 100 + d.day <= b for a, b in CLOSED[d.year])


def _asof(d):
    while not _session(d):
        d -= timedelta(days=1)
    return d.isoformat()


def _parse(raw, code, end, sina=False):
    resp = json.loads(raw)
    if sina:
        rows = [(r["day"], r["open"], r["close"], r["high"], r["low"], r["volume"], None)
                for r in resp if "2026-01-01" <= r["day"] <= end]
    else:
        data = resp["data"]
        if (resp["rc"] or data["code"] != code[:6] or data["name"] != NAMES[code]
                or data["market"] != 0):
            raise ValueError("北交所代码或公司名不匹配")
        rows = [row.split(",") for row in data["klines"]]
    bars = {}
    for day, op, cl, hi, lo, vol, _ in rows:
        d = date.fromisoformat(day)
        if (not _session(d) or d.isoformat() != day or day > end
                or (bars and day <= next(reversed(bars)))):
            raise ValueError("日线交易日异常")
        op, cl, hi, lo, vol = map(float, (op, cl, hi, lo, vol))
        if not all(isfinite(x) and x > 0 for x in (op, cl, hi, lo, vol)):
            continue
        if not lo <= min(op, cl) <= max(op, cl) <= hi:
            raise ValueError("日线价格异常")
        bars[day] = dict(open=op, close=cl, volume=vol)
    if not bars or next(reversed(bars)) != end:
        raise ValueError("未取得应有交易日的有效行情")
    return bars


def _load(code, cache, day, end):
    path = cache / f"{code}-{end}.json"
    if path.exists():
        return _parse(path.read_bytes(), code, end)
    sina = cache / f"{code[:6]}-sina-{end}.json"
    if sina.exists():
        return _parse(sina.read_bytes(), code, end, True)
    alt = ("https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData?"
           f"symbol=bj{code[:6]}&scale=240&ma=no&datalen=230")
    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?"
           f"secid=0.{code[:6]}&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57"
           f"&klt=101&fqt=0&beg=20260101&end={day:%Y%m%d}")
    for attempt, source in enumerate((url, alt)):
        try:
            with urlopen(Request(source, headers={"User-Agent": "Mozilla/5.0"}), timeout=8) as response:
                raw = response.read()
            bars = _parse(raw, code, end, bool(attempt))
            atomic(sina if attempt else path, raw)
            return bars
        except (OSError, HTTPException, ValueError, KeyError, TypeError):
            if attempt:
                raise


def _probability(bars):
    """Beta(5,5) 平滑的同方向历史频率，两个开盘价均须已经观察到。"""
    items = list(bars.items())[-122:]
    today = items[-1][1]
    up = today["close"] > today["open"]
    labels = []
    for (ds, s), (da, a), (db, b) in zip(items, items[1:], items[2:]):
        if (s["close"] > s["open"]) != up:
            continue
        if ds != _asof(date.fromisoformat(da) - timedelta(days=1)):
            continue
        if da != _asof(date.fromisoformat(db) - timedelta(days=1)):
            continue
        if not 0.7 <= b["open"] / a["close"] <= 1.3:
            continue
        labels.append(b["open"] > a["open"])
    return round((sum(labels) + 5) / (len(labels) + 10), 8) if len(labels) >= 20 else None


def _metrics(bars, dt):
    days = list(bars)
    prev = bars.get(_asof(date.fromisoformat(days[-1]) - timedelta(days=1)))
    monday = dt - timedelta(days=dt.weekday())
    prior = bars.get(_asof(monday - timedelta(days=1)))
    current = bars[days[-1]]
    daily = current["close"] / prev["close"] - 1 if prev else None
    week = current["close"] / prior["close"] - 1 if prior and days[-1] >= str(monday) else None
    return dict(**current, prev_close=prev and prev["close"]), daily, week, _probability(bars)


def _pct(v):
    return "—" if v is None else f"{v:+.2%}"


def update(day: str, cache: Path, previous: dict | None) -> dict:
    dt = date.fromisoformat(day)
    state = previous or ledger.initial(CAPITAL)
    if state.get("capital") != CAPITAL:
        raise ValueError("北交所账户本金不符，请检查账本版本")
    if day != dt.isoformat() or day < "2026-12-27":
        raise ValueError("日期超出已核验的北交所运行日历")
    end = _asof(min(dt, date.fromisoformat(EXIT)))
    if state["day"] and state["day"] > end:
        raise ValueError("拒绝回滚北交所账本")
    if day >= EXIT:
        state = dict(state, pending=None)
    if day > FINAL:
        return dict(state=state, markdown="### 北交所独立模拟账户\n\n本期已结项，停止交易及更新。")
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    bars, probs = {}, {}
    lines = ["### 北交所独立模拟账户", "", f"行情截至 {end}。两只股票独立于沪深资金池。", "",
             "|样本股|最近交易日|本周累计|T+1 至 T+2 开盘上涨概率|", "|---|---:|---:|---:|"]
    for code, name in NAMES.items():
        try:
            series = _load(code, cache, dt, end)
            bars[code], daily, week, p = _metrics(series, dt)
            if p is not None:
                probs[code] = p
            score = f"{p:.2%}" if p is not None else "样本不足"
            lines.append(f"|{name} {code[:6]}|{_pct(daily)}|{_pct(week)}|{score}|")
        except (OSError, HTTPException, ValueError, KeyError, TypeError):
            lines.append(f"|{name} {code[:6]}|待核验|—|—|")
    prior = _asof(date.fromisoformat(end) - timedelta(days=1))
    notes = []
    if day > EXIT:
        notes.append("首期结项。" if day == FINAL else "首期操盘结束。")
    elif day == EXIT and state["day"] != end:
        # 预先规定退出日，不受上一日模型信号影响。另一只股票停牌不妨碍卖出。
        state = ledger.step(state, end, bars, {}, limits=LIMITS)
        state["notes"] = [s.replace("卖出顺延", "卖出未成交") for s in state["notes"]]
        notes.extend(state["notes"])
    elif len(bars) != len(NAMES):
        notes.append("数据不全，暂停撮合并保留上次估值。")
    elif state["day"] != end:
        if state["day"] and state["day"] != prior:
            state = dict(state, pending=None)
            notes.append("中间交易日缺失，旧计划作废，不补单。")
        if not state["day"] or state["day"] != prior:
            # 首日与断档恢复日只估值，不用迟到的行情模拟订单。
            if state["position"]:
                state = dict(state, pending=dict(code=state["position"]["code"], day=end))
            notes.append("仅更新估值和下一交易日计划。")
        state = ledger.step(state, end, bars, probs if day < STOP_BUYS else {}, limits=LIMITS)
        state.update(probabilities=probs)
        notes.extend(state["notes"])
    if day == STOP_BUYS:
        state = dict(state, pending=None)
    if day != end:
        notes.append("休市。")
    trades = state["trades"] if state["day"] == day else []
    actions = "、".join(f"{'买入' if t['side'] == 'buy' else '卖出'}{NAMES[t['code']]} "
                       f"{t['qty']} 股，单价 {t['price']:.2f} 元" for t in trades)
    pos, plan = state["position"], state["pending"]
    held = f"{NAMES[pos['code']]} {pos['qty']} 股" if pos else "空仓"
    target = NAMES[plan["code"]] if plan else "空仓"
    if state["day"] != end:
        target = "暂停"
    instruction = f"下次开盘目标为{target}。"
    if day == STOP_BUYS:
        instruction = "停止生成买单，2 月 26 日开盘只卖不买。"
    elif day >= EXIT:
        if pos:
            instruction = f"仍有未卖出的持仓，按最近有效估价 {pos['mark']:.2f} 元计值。"
        else:
            instruction = "无剩余持仓。"
        instruction += "本期不再交易或生成新计划。"
    lines += ["", f"今日{actions or '无成交'}。{''.join(notes)}{instruction}",
              "", f"持仓为{held}，权益 {state['equity']:,.2f} 元，累计收益 {_pct(state['total_return'])}，"
              f"最大回撤 {state['max_drawdown']:.2%}，累计成本 {state['total_fees']:,.2f} 元。",
              "", "从总资金中分配 15,000 元，每次新开仓最多使用本账户可用现金的 20%。成本含模拟税费及双边各 5 个基点滑点。"
              "按未复权价估算，分红送转和流动性会影响结果。"]
    return dict(state=state, markdown="\n".join(lines))
