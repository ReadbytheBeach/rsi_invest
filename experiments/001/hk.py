"""中国企业港股观察。仅本地计算，不含任何交易接口。"""

from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import math
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import numpy as np

from fetch import atomic
from run import fit, predict


HK = ZoneInfo("Asia/Hong_Kong")
CNY_PER_HKD = 0.85483
START_HKD = round(35000 / CNY_PER_HKD, 2)
FIRST = date(2026, 12, 28)
LAST = date(2027, 2, 26)
NAMES = {"0700.HK": "腾讯控股", "1810.HK": "小米集团"}
LOTS = {"0700.HK": 100, "1810.HK": 200}
HOLIDAYS = {
    2026: "0101 0217 0218 0219 0403 0406 0407 0501 0525 0619 0701 1001 1019 1225".split(),
    2027: "0101 0208 0209 0326 0329 0405 0513 0609 0701 0916 1001 1008 1227".split(),
}


def session(day, delta=0):
    direction = 1 if delta > 0 else -1
    day += timedelta(days=delta)
    while day.year in HOLIDAYS:
        if day.weekday() < 5 and day.strftime("%m%d") not in HOLIDAYS[day.year]:
            return day
        day += timedelta(days=direction)
    raise ValueError("需更新港交所休市日历")


def read_public(path, url):
    if path.exists():
        return path.read_bytes()
    with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=10) as f:
        raw = f.read()
    return raw


def history(code, end, cache):
    path = cache / f"{code}-{end}.json"
    begin = datetime(2021, 1, 1, tzinfo=HK)
    stop = datetime.combine(end + timedelta(days=1), datetime.min.time(), HK)
    query = urlencode(dict(period1=int(begin.timestamp()), period2=int(stop.timestamp()),
                           interval="1d", events="div,splits"))
    raw = read_public(path, f"https://query1.finance.yahoo.com/v8/finance/chart/{code}?{query}")
    row, = json.loads(raw)["chart"]["result"]
    meta = row["meta"]
    if (meta["symbol"], meta["currency"], meta["instrumentType"], meta["dataGranularity"],
            meta["exchangeTimezoneName"]) != (code, "HKD", "EQUITY", "1d", "Asia/Hong_Kong"):
        raise ValueError("港币证券校验失败")
    dates = [datetime.fromtimestamp(t, HK).date() for t in row["timestamp"]]
    if dates != sorted(set(dates)) or dates[-1] > end or any(d.weekday() >= 5 for d in dates):
        raise ValueError("港股日线日期异常")
    q, = row["indicators"]["quote"]
    bars = {}
    for day, op, cl, vol in zip(dates, q["open"], q["close"], q["volume"], strict=True):
        if all(x and math.isfinite(x) and x > 0 for x in (op, cl, vol)):
            bars[day] = (round(op, 3), round(cl, 3))
    if dates[-1] == end and not path.exists():
        atomic(path, raw)
    audit = {"yahoo": sha256(raw).hexdigest()}
    # 部分半日市行情缺成交量。只用同一股票同一交易日的有效报价补足。
    sym = "hk0" + code[:4]
    for d in [d for d in dates[-10:] if d not in bars]:
        extra = cache / f"{code}-{d}.quote"
        if d != end and not extra.exists():
            continue
        quote = read_public(extra, f"https://qt.gtimg.cn/q={sym}")
        data = quote.decode("gb18030", "replace").split("~")
        if not data[0].startswith("v_" + sym + "=") or data[2] != sym[2:]:
            raise ValueError("备用报价代码错误")
        if data[30][:10] == d.strftime("%Y/%m/%d") and float(data[6]) > 0:
            op, cl = float(data[5]), round(q["close"][dates.index(d)], 3)
            if (0 < float(data[34]) <= min(op, cl) <= max(op, cl) <= float(data[33])
                    and abs(float(data[4]) - q["close"][dates.index(d)-1]) < 0.001):
                bars[d] = (op, cl)
                audit[str(d)] = sha256(quote).hexdigest()
                if not extra.exists():
                    atomic(extra, quote)
    return bars, audit


def forecast(bars, end):
    # 两股最近三个交易日的日内收益，下一交易日的阳线为标签。
    dates = sorted(set.union(*(set(b) for b in bars.values())))
    returns = np.array([[b[d][1] / b[d][0] - 1 if d in b else np.nan
                         for b in bars.values()] for d in dates])
    x = np.hstack([returns[:-2], returns[1:-1], returns[2:]])
    if dates[-1] != end or dates[-3:-1] != [session(session(end, -1), -1), session(end, -1)]:
        raise ValueError("港股最新窗口不完整")
    complete = np.isfinite(x).all(axis=1)
    train = (complete[:-1] & np.isfinite(returns[3:]).all(axis=1)
             & np.array([d.year <= 2025 for d in dates[3:]]))
    if train.sum() < 500 or not complete[-1]:
        raise ValueError("港股建模样本不足")
    scores = {}
    for i, code in enumerate(bars):
        model = fit(x[:-1][train], (returns[3:, i][train] > 0).astype(float))
        scores[code] = round(float(predict(model, x[-1])), 8)
    return scores, int(train.sum())


def simulate(previous, end, bars, audit):
    """仅可执行事先封存且目标日期精确匹配的单手纸面预案。"""
    state = dict(cash=START_HKD, fees=0.0, count=0, trade=None)
    if not previous:
        return state
    if previous["day"] > str(end):
        raise ValueError("港股账号日期逆序")
    if previous["day"] == str(end):
        return previous.copy()
    state.update({k: previous[k] for k in ("cash", "fees", "count")})
    code = previous.get("target")
    if not FIRST <= end <= LAST or not code or previous.get("next") != str(end):
        return state
    if end not in bars[code] or str(end) in audit[code]:
        return state
    op, cl = bars[code][end]
    qty = LOTS[code]
    buy, sell = round(op * qty, 2), round(cl * qty, 2)

    def fee(gross):
        return math.ceil(gross * 0.001) + round(gross * 0.001, 2)

    if round(buy + fee(buy), 2) <= state["cash"]:
        costs = round(fee(buy) + fee(sell), 2)
        net = round(sell - buy - costs, 2)
        state.update(cash=round(state["cash"] + net, 2), fees=round(state["fees"] + costs, 2),
                     count=state["count"] + 1,
                     trade=dict(code=code, qty=qty, buy=op, sell=cl, net=net, fees=costs))
    return state


def update(day: str, cache: Path, previous: dict | None) -> dict:
    now = datetime.now(HK)
    current = date.fromisoformat(day)
    if current > now.date() or (current == now.date() and now.hour < 17):
        raise ValueError("仅在港股盘后计算")
    end = session(min(current, LAST))
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    bars, audit = {}, {}
    for code in NAMES:
        bars[code], audit[code] = history(code, end, cache)
    # 休市日只展示最近行情。禁止把遗漏的周五预案补记为周末成交。
    if previous and current != end:
        previous = dict(previous, target=None) if previous["day"] != str(end) else previous
    state = simulate(previous, end, bars, audit)
    if current != end:
        state["trade"] = None
    next_session = session(end, 1)
    if not FIRST <= next_session <= LAST:
        state.update(day=str(end), next=None, samples=0, scores={}, target=None, sources=audit)
    elif not previous or previous["day"] != str(end):
        scores, n = forecast(bars, end)
        winner = max(scores, key=scores.get)
        state.update(day=str(end), next=str(next_session), samples=n, scores=scores,
                     target=winner if scores[winner] > 0.5 else None, sources=audit)
    lines = ["### 港股中国企业 · 独立港元模拟账户", "",
             f"行情截至 {end}。按上一交易日与上周末最后交易日收盘计算涨跌。", "",
             "| 公司 | 收盘（港元） | 当日 | 周至今 | 下个交易日日内上涨概率 |",
             "|---|---:|---:|---:|---:|"]
    monday = current - timedelta(days=current.weekday())
    base = session(monday - timedelta(days=1)) if end >= monday else None
    for code, name in NAMES.items():
        b = bars[code]
        close = b[end][1]

        def change(d):
            return f"{close / b[d][1] - 1:+.2%}" if d in b else "缺数据"

        weekly = change(base) if base else ""
        score = f"{state['scores'][code]:.2%}" if state["scores"] else "—"
        lines.append(f"| {name} {code} | {close:.2f} | {change(session(end, -1))} | "
                     f"{weekly} | {score} |")
    trade = state["trade"]
    if trade and str(end) == day:
        action = (f"模拟 {trade['code']} 共 {trade['qty']} 股，开盘 {trade['buy']:.2f} 买入，"
                  f"收盘 {trade['sell']:.2f} 卖出，扣费 {trade['fees']:.2f} 后盈亏 {trade['net']:+.2f} 港元。")
    else:
        action = "今日无模拟成交。"
    plan = NAMES[state["target"]] + "一手" if state["target"] else "空仓"
    outlook = f"{state['next']} 的模拟预案为{plan}。" if state["next"] else "本期无后续交易计划。"
    lines += ["", f"{action}收盘空仓，权益 {state['cash']:,.2f} 港元，累计成本 {state['fees']:.2f} 港元。"
              f"{outlook}",
              "", f"本账户从总本金分配人民币 35,000 元，按每港元 {CNY_PER_HKD} 元固定折算，"
              f"初始 {START_HKD:,.2f} 港元，不计汇兑损益。每次只模拟一手，资金不足则跳过。"
              "每侧计 0.1% 印花税并向上取整至港元，另估 0.1% 综合费用和滑点。"
              "只按开收盘价模拟，不保证成交。日内上涨概率未扣成本，未验证获利能力。"]
    if any(str(end) in a for a in audit.values()):
        lines += ["", "当日雅虎日线缺量，以腾讯的开盘价和成交量校验，雅虎收盘价作估算。该日不记成交。"]
    return {"state": state, "markdown": "\n".join(lines) + "\n"}
