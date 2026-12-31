"""Twenty-four hour clock in UTC+8. No broker functionality."""
from datetime import date, timedelta, datetime
from decimal import Decimal
import json
from pathlib import Path
from statistics import mean

import allocation
import auction
import bj
import book
import brief
import charts
import decisions
import fetch
import hk
import ledger
import intraday
import open_check
import portfolio
import run
import signals_extra

ZERO, START, EXIT, END = "2026-12-27", "2026-12-28", "2027-02-26", "2027-02-28"
NAMES = book.NAMES
CAP = 100000


def return_target(row):
    """The account already includes fill costs. Compare integer cents before rounding returns."""
    days = (date.fromisoformat(END) - date.fromisoformat(START)).days
    elapsed = min(days, max(0, (date.fromisoformat(row["day"]) - date.fromisoformat(ZERO)).days))
    # Strictly above 100% compounded over a 365-day year, including idle cash.
    cents = int(Decimal(str(row["state"]["equity"])) * 100)
    minimum = int(CAP * 100 * Decimal(2) ** (Decimal(days) / 365)) + 1
    met = annualized = None
    status = "期初" if not elapsed else "跟踪中"
    if row["day"] == END:
        settled = (all(row[k].get("day") == EXIT for k in ("main", "bj", "hk"))
                   and not any(row[k].get("position") for k in ("main", "bj"))
                   and not row.get("status")
                   and not any(row[k].get("unverified") for k in ("main", "bj", "hk"))
                   and not row["hk"].get("unsettled") and not row["hk"].get("position")
                   and not row["hk"].get("custody"))
        if settled:
            annualized = (cents / (100 * CAP)) ** (365 / days) - 1
            met = cents >= minimum
            status = "达标" if met else "未达标"
        else:
            status = "待核验，存在未平仓或未结算市场"
    return dict(days=days, elapsed=elapsed, minimum_equity=minimum / 100,
                net_profit=(cents - CAP * 100) / 100, shortfall=max(minimum - cents, 0) / 100,
                annualized=annualized, met=met, status=status)


def goal_line(goal):
    result = (f"按本期净收益折算年化 {goal['annualized']:.6%}。"
              if goal["annualized"] is not None else "结项时再核算年化。")
    return (f"**扣费后复利年化目标 > 100%**　{goal['status']} · 第 {goal['elapsed']}/{goal['days']} 天。"
            f"组合净盈亏 {goal['net_profit']:+,.2f} 元，期末净权益门槛 {goal['minimum_equity']:,.2f} 元，"
            f"尚差 {goal['shortfall']:,.2f} 元。{result}"
            " [计算口径](../journal/README.md#换算与验收)")


def probability(value):
    return "—" if value is None else f"{value:.2%}"


def fmt(value):
    return "—" if value is None else f"{value:+.2%}"


def write(path, text):
    path.parent.mkdir(exist_ok=True, parents=True)
    fetch.atomic(path, text.encode("utf-8"))


def ready(d):
    return bj._asof(d)


def advance(state, bars, end, probs):
    if not bj._session(date.fromisoformat(end)):
        raise ValueError("沪深休市日不处理委托")
    if state["day"] == end:
        return state
    if state["day"] and state["day"] > end:
        raise ValueError("不允许倒序")
    if end >= "2027-02-25":
        probs = {}
    if state["day"] != ready(date.fromisoformat(end) - timedelta(days=1)):
        # Never invent orders on dates without a stored plan.
        state = dict(state, order=None, pending=None)
    if end == EXIT:
        order = state.get("order")
        state = dict(state, pending=None, order=order if order and order["side"] == "sell" else None)
    result = book.settle(state, end, bars, probs)
    if end == EXIT:
        result.update(order=None, pending=None)
    return result


def account(day, main, north, port, history):
    if port.get("currency") != "CNY":
        raise ValueError("南向账户尚未按人民币结算")
    equity = round(main["equity"] + north["equity"] + port["equity"], 2)
    peak = max([CAP, equity] + [r["state"]["equity"] for r in history])
    dd = 1 - equity / peak
    fees = round(main["total_fees"] + north["total_fees"] + port["fees"], 2)
    return dict(equity=equity, day=day, total_return=round(equity/CAP-1, 8),
                cash=round(main["cash"] + north["cash"] + port["cash"], 2),
                available=round(main["cash"] + north["cash"] + port["available"], 2),
                held_value=round(sum((x["position"] or {}).get("mark", 0) *
                                     (x["position"] or {}).get("qty", 0) for x in (main, north))
                                 + (port["position"] or {}).get("mark", 0), 2),
                trade_count=main["trade_count"] + north["trade_count"] + port["trade_count"],
                total_fees=fees, position=main["position"], pending=main["pending"],
                drawdown=dd, max_drawdown=max([dd] + [r["state"]["max_drawdown"] for r in history]),
                notes=[f"沪深 {main['equity']:,.2f} 元 · 北交 {north['equity']:,.2f} 元 · 港股通 {port['equity']:,.2f} 元"])


def score(history, bars, end):
    """Only score estimates recorded before both opens. Count each forecast once."""
    values = []
    seen = set()
    ds = list(bars)
    for row in history:
        d = row["main"]["day"]
        if not d or d in seen or d not in ds:
            continue
        seen.add(d)
        idx = ds.index(d)
        if idx+2 >= len(ds) or ds[idx+2] > end:
            continue
        a, b = ds[idx+1:idx+3]
        for s, p in row["signals"].items():
            op1, op2 = (bars[t].get(s, {}).get("adj_open") for t in (a, b))
            q = row["own_signals"].get(s)
            if op1 and op2 and q is not None:
                y = int(op2 > op1)
                values.append(((p - y)**2, (q-y)**2, int((p >= .5) == y)))
    if not values:
        return dict(n=0)
    return dict(n=len(values), brier=mean(r[0] for r in values),
                own_brier=mean(r[1] for r in values), hit=mean(r[2] for r in values))


def submarket(mod, day, cache, old, name, **kwargs):
    try:
        return mod.update(day, cache / "observations" / mod.__name__, old, **kwargs)
    except Exception as exc:
        print(name, type(exc).__name__)
        if mod is bj and bj.paused(day):
            raise  # 暂停时禁止通过兜底路径带回旧委托或吞掉账本异常。
        if mod is hk:
            old = hk._prior(old)
        fallback = ledger.initial(15000) if mod is bj else hk.initial()
        return dict(state=dict(old or fallback, unverified=True), markdown=f"### {name}\n\n行情未通过校验。冻结该账户，未补记交易。")


def collect(day, cache, history, offline=False):
    when = date.fromisoformat(day)
    if not ZERO <= day <= END or day > str(datetime.now(fetch.CN).date()):
        raise ValueError("日期超出试运行区间")
    if history and day <= history[-1]["day"]:
        raise ValueError("日期重复或倒序")
    end = ready(when)
    monday = str(when-timedelta(days=when.weekday()))
    prev = history[-1] if history else {}
    evidence = auction.read(cache, day)
    if bj.paused(day):
        evidence = {s: q for s, q in evidence.items() if s in NAMES}
    main = prev.get("main", ledger.initial(50000))
    own = prev.get("own", ledger.initial(50000))
    if day == START and prev.get("day") == ZERO:
        # The initial packet predated the order schema. Freeze separately before opening.
        first = json.loads((book.HERE / "first_orders.json").read_bytes())
        for name, before in (("main", main), ("own", own)):
            order = first[name]
            ref = {order["code"]: {"close":order["reference"]}}
            if first["session"] != day or ledger.prepare(before, ref) != order:
                raise ValueError("期初委托与原有信号不匹配")
        main, own = dict(main, order=first["main"]), dict(own, order=first["own"])
    signals, control = prev.get("signals", {}), prev.get("own_signals", {})
    main = intraday.gate(cache, day, "main", main)
    own = intraday.gate(cache, day, "own", own)
    north_prior = intraday.gate(cache, day, "bj", prev.get("bj", ledger.initial(15000)))
    checks = {}
    missing = dict.fromkeys(NAMES)
    daily, week, status = missing, missing, ""
    scores = prev.get("evaluation", dict(n=0))
    sensitivity = prev.get("sensitivity")
    folder = cache / "paper"
    if not offline and main["day"] != end:
        folder = cache / "snapshots" / end
    elif (cache / "snapshots" / end).is_dir():
        folder = cache / "snapshots" / end
    try:
        if not offline and (not (folder/"sources.json").exists() or prev.get("status")):
            fetch.fetch(folder, date.fromisoformat(end), benchmark=False)
        (ds, closes, *_), audit = run.load(folder, daily=True)
        if str(ds[-1]) != end or any(a["last"] != end for a in audit.values()):
            raise ValueError("行情滞后")
        bars = book.records(folder)
        if len(bars[end]) != len(NAMES) or not any(v["close"] for v in bars[end].values()):
            raise ValueError("行情不齐")
        if day != end and day != ZERO and main["day"] != end:
            raise ValueError("休市日不回填漏记成交")
        if day >= intraday.START:
            # 只核对本期评分涉及的开盘价，不改变训练和原始行情。
            for session in (s for s in bars if START <= s <= end):
                for symbol, bar in bars[session].items():
                    observed = evidence.get(symbol) if session == day else None
                    verified = open_check.verified_bar(folder, symbol, session, bar, observed)
                    bars[session][symbol] = verified
                    if session == day and verified.get("open_check"):
                        checks[symbol] = verified["open_check"]
        for symbol, bar in bars[end].items():
            bar["auction"] = evidence.get(symbol)
        models = json.loads((book.HERE/"results.json").read_bytes())
        p = run.live_scores(ds, closes, models["frozen_graph"])[end]

        def settle_account(account_state, new_scores):
            held = account_state.get("position")
            if held and account_state["day"] < end:
                code = held["code"]
                for session, data in bars.items():
                    if account_state["day"] < session < end:
                        b = data.get(code, {})
                        if b.get("div") or b.get("split", 1) != 1:
                            raise ValueError("中间交易日发生公司行动，待核验")
            return advance(account_state, bars[end], end, new_scores)

        new_main = settle_account(main, p)
        try:
            q = run.live_scores(ds, closes, models["frozen_own"])[end]
            new_own = settle_account(own, q)
        except Exception as exc:
            print("Control unavailable", type(exc).__name__)
            q = {}
            new_own = dict(own, pending=None, order=None, trades=[], unverified=True,
                           notes=["个股对照待核验，不影响主账户入账。"])
        if new_main.get("unverified"):
            status = "持仓估值或权益变动尚待核实。"
        try:
            scores = score(history, bars, end)
            daily, week = book.change(bars, end, end), book.change(bars, monday, end)
        except Exception as exc:
            print("Performance statistics unavailable", type(exc).__name__)
            scores = dict(n=0, unavailable=True)
        if main["day"] != end:
            signals, control = p, q
            # Diagnostic only. A missing explanation cannot change the trading decision.
            sensitivity = None
            if len(ds) >= 4 and p:
                try:
                    sensitivity = portfolio.sensitivity(end, p, closes, models["frozen_graph"])
                except Exception:
                    print("Signal sensitivity unavailable", end)
        main, own = new_main, new_own
    except Exception as exc:
        print("MAIN", type(exc).__name__, str(exc)[:140])
        status = "沪深行情缺失或校验失败，冻结账户和估值，没有新增指令。"
    if offline:
        obs = sorted((cache/"observations").glob(day.replace("-","")+"T*.json"))
        extras = signals_extra.summarize(day, json.loads(obs[-1].read_bytes()) if obs else {})
    else:
        extras = signals_extra.observe(day, cache, trading=day == end)
    north = submarket(bj, day, cache, north_prior, "北交所", auction=evidence)
    port = submarket(hk, day, cache, prev.get("hk"), "港股通")
    state = account(day, main, north["state"], port["state"], history)
    weekly = end != day or not hk.south(when)
    row = dict(day=day, main=main, own=own, bj=north["state"], hk=port["state"], state=state,
                signals=signals, own_signals=control, evaluation=scores, observations=extras,
                auction_checked=sorted(evidence), sensitivity=sensitivity,
                changes=daily, week=week, status=status, weekly=weekly, monday=monday,
                details=north["markdown"]+"\n\n"+port["markdown"])
    if day >= intraday.START:
        row["open_checks"] = checks
        row["intraday"] = intraday.reconciliation(cache, row)
    if day >= START:
        decisions.assess(row, history, decisions.read_alerts(cache, day))
        row["details"] = (decisions.market_text(row, "bj", north) + "\n\n"
                          + decisions.market_text(row, "hk", port))
    return row


def plan(s):
    if not s.get("day"):
        return "待核验"
    if portfolio.veto(s):
        return "暂缓新买入"
    if s["pending"]:
        t = s["pending"]
        return f"{NAMES[t['code']][1]}（{t['probability']:.2%}）"
    return "不新开仓"


def execution(state):
    order, pos = state.get("order") or {}, state.get("position") or {}
    return (pos.get("code"), pos.get("qty"), order.get("side"), order.get("code"),
            order.get("qty"), order.get("limit"))


def strategy(row, prev):
    d, s, o, ev = row["day"], row["main"], row["own"], row["evaluation"]
    spread = s["equity"] - o["equity"]
    delta = spread - (prev["main"]["equity"] - prev["own"]["equity"] if prev else 0)
    cost = s["total_fees"] - (prev["main"]["total_fees"] if prev else 0)
    if ev["n"]:
        result = (f"已到期 {ev['n']} 个配对股日。产业图 Brier 为 {ev['brier']:.6f}，"
                  f"个股为 {ev['own_brier']:.6f}。产业图方向命中率 {ev['hit']:.2%}。")
    else:
        result = "尚无走完两个后续开盘的配对预测，方向命中率和 Brier 暂不计分。"
    if row["status"]:
        lesson = row["status"]
    elif portfolio.veto(s):
        lesson = portfolio.veto(s)
    elif d == ZERO:
        lesson = ("历史回放中的模拟成本达到 12,725.60 元。每次信号改变都换仓的代价值得单独检验。"
                  "先保留原规则，再研究增加换仓门槛能否降低费用。")
    elif d >= EXIT:
        lesson = "已进入结项阶段。核对剩余持仓、未成交和费用，不再发出新的买入指令。"
    elif s["day"] != d:
        lesson = "沪深休市。沿用已记录的计划，休市日不增加命中率样本。"
    elif s["notes"]:
        lesson = "执行约束影响了今天的结果。逐条复核开盘可成交性、最小申报量及公司行动。"
    elif cost > 0 and delta <= 0:
        lesson = "本日发生费用，产业图相对个股的权益差没有改善。保留为换仓反例，跟踪换仓后两日结果。"
    elif execution(s) == execution(o):
        lesson = "两套规则给出了相同计划。优先检查两者产生不同选择的日期。"
    else:
        lesson = "记录两种决策的差异，等到预测窗口结束后比较实际交易结果，避免用未实现的上涨概率替代收益。"
    return f"""# {d} · 自动化交易策略记录

{lesson}

```mermaid
flowchart TD
    A["截至最近收盘的三日价格变化"] --> B["个股和直接上游"]
    A --> C["只看个股"]
    B --> D["主策略 · {plan(s)}"]
    C --> E["对照 · {plan(o)}"]
    D --> F["按同一预算和费用规则模拟"]
    E --> F
    F --> G["主策略减对照权益差 {spread:+.2f} 元"]
```

| 沪深策略 | 权益（元） | 累计费用（元） | 最大回撤 |
|---|---:|---:|---:|
| 产业关系图 | {s['equity']:,.2f} | {s['total_fees']:,.2f} | {s['max_drawdown']:.2%} |
| 个股对照 | {o['equity']:,.2f} | {o['total_fees']:,.2f} | {o['max_drawdown']:.2%} |

今日主策略成本 {cost:,.2f} 元，权益差比上期变化 {delta:+.2f} 元。两者各按 5 万元比较，对照不计入总资产。{result}

{decisions.summary(row)}
**执行规则**　模型先选上涨概率最高且超过 50% 的样本。复盘和突发事件检查只可收紧新开仓条件。已有同股就续持，换股当日只卖，之后依新信号再决定买入。概率不包含涨跌幅大小与费用。即使猜对方向，收益也可能不足以覆盖成本。

**后续检验**　对预先固定的两套策略同时比较扣费收益、回撤和概率误差。若增加上游输入持续扩大误差或增加交易成本，保留反例，不自动把当日经验写回模型。样本少时只记事实。

[当日报告](../reports/{d}.md) · [账本](../paper/{d}.json) · [执行规则](../experiments/001/ledger.py)
"""


def flow_note(row, history):
    """只比较连续交易日各自封存的同花顺方向。缺失不能跨日拼接。"""
    day, obs = row["day"], row["observations"]
    if not any("ths_flow" in item for item in obs.values()) or ready(date.fromisoformat(day)) != day:
        return ""
    days = [day]
    for _ in range(2):
        days.insert(0, ready(date.fromisoformat(days[0]) - timedelta(days=1)))
    snapshots = {r["day"]: r.get("observations", {}) for r in history if r["day"] < day}
    snapshots[day] = obs
    groups = {1: [], -1: [], 0: [], None: []}
    streak = {1: [], -1: []}
    opposite = {1: [], -1: []}
    complete = 0
    for code, (_, name) in NAMES.items():
        series = [snapshots.get(d, {}).get(code, {}).get("ths_flow") for d in days]
        current = series[-1]
        groups[current].append(name)
        if None not in series:
            complete += 1
            if current and series.count(current) == 3:
                streak[current].append(name)
        change = row["changes"].get(code)
        if current and change is not None and current * change < 0:
            opposite[current].append(name)

    def names(items, prefix=""):
        return prefix + "、".join(items) if items else "—"

    def count(items):
        return f"{len(items)} 只（{names(items)}）" if items else "0 只"

    n = len(NAMES) - len(groups[None])
    lines = [f"**同花顺大单方向**　沪深样本当日可核验 {n}/{len(NAMES)} 只。与东方财富金额分开统计，不参与模拟买卖。"]
    if n:
        lines += ["", "| 观察项 | 净流入 | 净流出 |", "|---|---|---|",
                  f"| 当日 | {names(groups[1])} | {names(groups[-1])} |",
                  f"| 连续三交易日（资料齐全 {complete} 只） | {names(streak[1])} | {names(streak[-1])} |",
                  f"| 与当天涨跌相反 | {names(opposite[1], '跌 ')} | {names(opposite[-1], '涨 ')} |", "",
                  f"净额为零 {count(groups[0])}。数据缺失 {count(groups[None])}。“—” 表示没有可列出的样本。"]
    return "\n\n" + "\n".join(lines)


def render(row, history, output, *, shadow_note=""):
    day, s, total = row["day"], row["main"], row["state"]
    weekly = row["weekly"]
    prev = history[-1] if history else None
    records = history + [row]
    series = [(r["day"], r["state"]["equity"]) for r in records]
    start = row["monday"]
    previous = [r for r in history if r["day"] < start]
    base = previous[-1]["state"] if previous else ledger.initial()
    points = ([p for p in series if p[0] < start][-1:] + [p for p in series if p[0] >= start]
              if weekly and day != END else series)
    changes = row["week"] if weekly else row["changes"]
    image = charts.render(day, points, {book.label(k): v for k, v in changes.items()}, weekly)
    title = "两个月结项与本周复盘" if day == END else "休市日与本周复盘" if weekly else "盘后模拟交易"
    delta = total["equity"] - (prev["state"]["equity"] if prev else CAP)
    w = total["equity"] - base["equity"]
    actions = s["trades"] if s["day"] == day else []
    trade_lines = [f"{'买入' if t['side']=='buy' else '卖出'} {NAMES[t['code']][1]} {t['qty']} 股，"
                   f"单价 {t['price']:.2f}，含滑点的费用 {t['fees']:.2f} 元。" for t in actions]
    pos = s["position"]
    textpos = f"{NAMES[pos['code']][1]} {pos['qty']} 股" if pos else "空仓"
    current = row["status"] or f"沪深行情截至 {s['day']}，当前{textpos}。"
    if day >= EXIT:
        current += "试验停止开仓。未成交持仓继续列示，不假设清仓成功。"
    if day == ZERO:
        current += "今日初始化，未回填历史交易。图中的行业涨跌发生在开户前。"
    available = total.get("available", total["cash"])
    held = total.get("held_value", total["equity"] - total["cash"])
    area = "沪深" if row["bj"].get("paused") else "沪深及北交所"
    cash_label = "组合账面可用现金（含北交所预留）" if row["bj"].get("paused") else "组合可用现金"
    rows = [f"# {day} · {title}", "",
            f"**模拟总权益 {total['equity']:,.2f} 元**　当日 {delta:+,.2f} 元　累计 {fmt(total['total_return'])}　最大回撤 {total['max_drawdown']:.2%}",
            "", current, "", f"![模拟账户走势和行业变化]({day}.svg)", "",
            f"本周从 {start} 起，组合变动 {w:+,.2f} 元（{fmt(w/base['equity'])}），新增 "
            f"{total['trade_count']-base['trade_count']} 笔成交，模拟成本 {total['total_fees']-base['total_fees']:.2f} 元。"
            f"累计成本 {total['total_fees']:,.2f} 元。周末与节假日按各市场分别结算。", "",
            "## 风险敞口与模拟决策", "",
            f"{cash_label} {available:,.2f} 元，收盘持仓市值占比 {held/total['equity']:.2%}。"
            "本金 10 万元人民币，港股通按人民币记账，未交收资金不用于新开仓。",
            "", f"沪深权益 {s['equity']:,.2f} 元。{' '.join(trade_lines) or '今日无沪深模拟成交。'}"
            + (" ".join(s["notes"]) if day == s["day"] else "") + (" 预案冻结。" if row["status"] else f" 沪深模型信号为{plan(s)}。"), "",
            "## 沪深行情与模型", "",
            "| 行业样本 | 代码 | 最近一日 | 周至今 | 产业图 | 只看个股 |", "|---|---|---:|---:|---:|---:|"]
    for code in NAMES:
        rows.append(f"| {book.label(code)} | {code[:6]} | {fmt(row['changes'][code])} | {fmt(row['week'][code])} | "
                    f"{probability(row['signals'].get(code))} | {probability(row['own_signals'].get(code))} |")
    obs = row["observations"]
    news = [x for x in obs.values() if x["news"] is not None]
    funds = [x["net"] for x in obs.values() if x["net"] is not None]
    counts = (f"有 {len(news)} 股共 {sum(x['news'] for x in news)} 条个股标题样本，正向词与负向词各命中 "
              f"{sum(x['positive'] for x in news)} 和 {sum(x['negative'] for x in news)} 条。" if news else "无可核验的当日标题样本。")
    net = f"{len(funds)} 股有资金数据，合计净流入 {sum(funds)/10000:+,.2f} 万元。" if funds else "当日大单资金数据缺失或休市。"
    direction = flow_note(row, history)
    if direction:
        net = "东方财富大单与超大单合计口径下，" + (net if funds else "当日金额缺失。")
    rows.extend(["", "后两列表示下一交易日开盘到再下一交易日开盘的上涨概率。预测与涨跌幅均按单只股票展示。", "",
                 "## 新闻情绪与资金观察", "", counts+net+"这两项只旁观，不参与下单。缺失不当作零。"+direction, "",
                 "## 其他市场", "",row["details"], "", "## 策略评价", "",
                 f"沪深产业图对个股对照的累计权益差为 {s['equity']-row['own']['equity']:+.2f} 元。"
                 f"已有 {row['evaluation']['n']} 条到期配对预测。对照账户不计入本金。", "",
                 f"[今日策略复盘](../strategies/{day}.md) · [当日账本和信号](../paper/{day}.json) · [实验方法](../experiments/001/README.md) · [交流总表](../journal/README.md)", "",
                 "只记录研究用虚拟交易，不连接券商。模拟开盘成交、费用和流动性与真实交易可能不同。", ""])
    goal = return_target(row)
    snapshot = None
    if day >= START:
        row["goal"] = goal
        snapshot, trades = portfolio.build(row, history)
        row["portfolio"] = snapshot
        figure = f"{day}-allocation.svg"
        trade_path = f"paper/trades/{day}.csv"
        write(output/"reports"/figure, allocation.render(snapshot))
        write(output/trade_path, portfolio.trade_csv(trades))
        section = portfolio.markdown(snapshot, figure, "../" + trade_path)
        brief.export(dict(portfolio=snapshot, policy=row.get("policy"), opening=False, weekly=weekly,
                          week_pnl=round(w,2)), output/"reports"/f"{day}.pptx")
        rows[4:4] = [f"[下载三页交易简报 PPT]({day}.pptx)", "", goal_line(goal), "", section, "", decisions.summary(row), "",
                     f"{area}已核对 {len(row.get('auction_checked', []))} 只股票的开盘竞价快照。"
                     "未核实的成交不入账。", "", "## 权益走势与行业变化", ""]
    if row.get("intraday"):
        if row["own"].get("unverified"):
            rows.insert(-2, "个股对照账户待核验，本次差额仅按最近可用估值列示。")
        if row["evaluation"].get("unavailable"):
            rows.insert(-2, "当日方向预测统计未完成，不能据此判断模型效果。")
        rows.insert(-2, intraday.markdown(row))
    note = ""
    if row.get("rag"):
        import rag
        note = "\n" + rag.markdown(row["rag"])
        rows.insert(-2, note)
    if shadow_note:
        rows.insert(-2, "\n" + shadow_note + "\n")
        note += "\n\n" + shadow_note + "\n"
    md = "\n".join(rows)
    write(output/"reports"/f"{day}.md", md)
    write(output/"reports"/"latest.md", md)
    write(output/"reports"/f"{day}.svg", image)
    write(output/"strategies"/f"{day}.md", strategy(row, prev) + note)
    write(output/"paper"/f"{day}.json", json.dumps(row, indent=2, ensure_ascii=False, allow_nan=False)+"\n")
    if weekly:
        key = date.fromisoformat(day).strftime("%G-W%V")
        weekly_md = md.replace("](../", "](../../").replace(f"]({day}", f"](../{day}")
        write(output/"reports"/"weekly"/f"{key}.md", weekly_md)
    return dict(day=day, state=total, series=series, signals=row["signals"], goal=goal, portfolio=snapshot, rag=row.get("rag"))
