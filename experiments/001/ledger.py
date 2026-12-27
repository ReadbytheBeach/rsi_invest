"""境内 A 股纸面账户。按交易日依次调用，先执行昨晚计划，再生成今晚计划。"""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite


# 自 2024 年回放起使用的固定情景。仅覆盖实验样本中的普通交易日。
LIMITS = {
    "002371.SZ": 10, "688981.SS": 20, "688126.SS": 20,
    "002475.SZ": 10, "300024.SZ": 20, "002230.SZ": 10,
    "600362.SS": 10, "601088.SS": 10, "688202.SS": 20,
}


def initial(capital=100000.0):
    return dict(day=None, capital=capital, cash=capital, equity=capital, peak=capital,
                drawdown=0.0, max_drawdown=0.0, total_return=0.0,
                position=None, pending=None, trades=[], notes=[],
                trade_count=0, total_fees=0.0)


def _money(x):
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _positive(value):
    return value is not None and isfinite(value) and value > 0


def _opening(code, bar, limits=LIMITS):
    # 成交量仅用于区分有无交易，不能使用全日高低、收盘价或成交量大小筛选。
    if not all(_positive(bar.get(k)) for k in ("open", "volume", "prev_close")):
        return None
    price, prev = _money(bar["open"]), Decimal(str(_money(bar["prev_close"])))
    limit = Decimal(limits[code]) / 100
    if _money(prev * (1 - limit)) < price < _money(prev * (1 + limit)):
        return price
    return None


def _trade(day, code, side, qty, price, signal_day):
    gross = Decimal(str(price)) * qty
    costs = dict(commission=max(5.0, _money(gross * Decimal("0.0003"))),
                 transfer=_money(gross * Decimal("0.00001")),
                 stamp=_money(gross * Decimal("0.0005")) if side == "sell" else 0.0,
                 slippage=_money(gross * Decimal("0.0005")))
    return dict(day=day, code=code, side=side, qty=qty, price=price,
                gross=float(gross), signal_day=signal_day,
                fees=_money(sum(costs.values())), **costs)


def pick(day, signals, limits=LIMITS):
    """从收盘后产生的概率选出下一交易日的目标，同分按代码升序。"""
    if not signals:
        return None
    for code, prob in signals.items():
        if code not in limits or not 0 <= prob <= 1:
            raise ValueError(f"无效股票或概率 {code}")
    code = min(signals, key=lambda s: (-signals[s], s))
    if signals[code] > 0.5:
        return dict(day=day, code=code, probability=float(signals[code]))
    return None


def step(state, day, bars, signals, limits=LIMITS):
    """返回当日收盘快照。bars 为未复权价。停牌可省略股票，缺席交易日不可省略。"""
    if date.fromisoformat(day).isoformat() != day or (state["day"] and day <= state["day"]):
        raise ValueError("交易日期须严格递增")
    cash, plan = state["cash"], state["pending"]
    pos = state["position"].copy() if state["position"] else None
    trades, notes = [], []
    target = plan["code"] if plan else None

    # 若昨晚仍选中持仓，直接续持，避免虚构一次卖出再买入。
    if pos and pos["code"] != target:
        code = pos["code"]
        price = _opening(code, bars.get(code) or {}, limits)
        if price is None:
            notes.append(f"{code} 缺量价或开盘触板，卖出顺延")
        else:
            sell = _trade(day, code, "sell", pos["qty"], price, state["day"])
            cash = _money(cash + sell["gross"] - sell["fees"])
            trades.append(sell)
            pos = None

    if target and not pos:
        price = _opening(target, bars.get(target) or {}, limits)
        if price is None:
            notes.append(f"{target} 缺量价或开盘触板，取消买入")
        else:
            budget = min(20000.0, cash * 0.20)
            qty = int(budget / (100 * price)) * 100
            minimum = 200 if target.startswith("688") else 100
            while qty >= minimum:
                buy = _trade(day, target, "buy", qty, price, plan["day"])
                cost = _money(buy["gross"] + buy["fees"])
                if cost <= budget:
                    cash = _money(cash - cost)
                    trades.append(buy)
                    pos = dict(code=target, qty=qty, price=price, day=day, mark=price)
                    break
                qty -= 100
            else:
                notes.append(f"{target} 预算不足最低申报量，取消买入")
    elif target and pos["code"] != target:
        notes.append(f"{target} 原持仓未清，取消买入")

    equity = cash
    if pos:
        closing = (bars.get(pos["code"]) or {}).get("close")
        if _positive(closing):
            pos["mark"] = _money(closing)
        else:
            notes.append(f"{pos['code']} 缺收盘价，沿用上次估价")
        equity = _money(cash + pos["mark"] * pos["qty"])
    peak = max(equity, state["peak"])
    drawdown = round(1 - equity / peak, 10)
    return dict(day=day, capital=state["capital"], cash=cash, equity=equity, peak=peak,
                drawdown=drawdown, max_drawdown=max(drawdown, state["max_drawdown"]),
                total_return=round(equity / state["capital"] - 1, 10),
                position=pos, pending=pick(day, signals, limits), trades=trades, notes=notes,
                trade_count=state["trade_count"] + len(trades),
                total_fees=_money(state["total_fees"] + sum(t["fees"] for t in trades)))
