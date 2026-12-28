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
                position=None, pending=None, order=None, trades=[], notes=[],
                trade_count=0, total_fees=0.0)


def _money(x):
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _positive(value):
    return value is not None and isfinite(value) and value > 0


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


def bands(price, pct):
    ref = Decimal(str(price))
    limit = Decimal(pct) / 100
    return _money(ref * (1 - limit)), _money(ref * (1 + limit))


def prepare(state, bars, limits=LIMITS):
    """Only prior-close inputs, and at most one side of one instrument."""
    pos, signal = state["position"], state["pending"]
    target = signal["code"] if signal else None
    if pos and pos["code"] == target:
        return None
    code = pos["code"] if pos else target
    if not code or code not in limits:
        return None
    ref = bars.get(code, {}).get("close")
    if not _positive(ref) or _money(ref) != ref:
        return None
    lower, upper = bands(ref, limits[code])
    maximum = 100000 if code.startswith("688") else 300000 if code.startswith("30") else 1000000
    if pos:
        side, qty, limit = "sell", pos["qty"], lower
    else:
        # Our 2% entry buffer is a portfolio choice, not an exchange rule.
        limit = min(upper, _money(Decimal(str(ref)) * Decimal("1.02")))
        budget = min(20000.0, state["cash"] * .20)
        side = "buy"
        qty = min(maximum, int(budget / (100 * limit)) * 100)
        while qty >= (200 if code.startswith("688") else 100):
            trial = _trade(None, code, side, qty, limit, state["day"])
            if _money(trial["gross"] + trial["fees"]) <= budget:
                break
            qty -= 100
        else:
            return None
    if not 0 < qty <= maximum or int(qty) != qty:
        return None
    return dict(code=code, side=side, qty=qty, limit=limit, reference=ref, day=state["day"])


def _fill(order, day, bar, limits, historical):
    if not all(_positive(bar.get(k)) for k in ("open", "prev_close", "volume")):
        return None
    price, ref = bar["open"], bar["prev_close"]
    low, high = bands(ref, limits[order["code"]])
    if ref != order["reference"] or not low < price < high or _money(price) != price:
        return None
    if not historical:
        a = bar.get("auction") or {}
        if (a.get("day") != day or a.get("open") != price or a.get("prev_close") != ref
                or a.get("upper") != high or a.get("lower") != low
                or not _positive(a.get("volume")) or a["volume"] < order["qty"]):
            return None
    if order["side"] == "buy" and not price < order["limit"] <= high:
        return None
    if order["side"] == "sell" and not low <= order["limit"] < price:
        return None
    trade = _trade(day, order["code"], order["side"], order["qty"], price, order["day"])
    trade.update(limit=order["limit"], source="daily_proxy" if historical else "auction")
    return trade


def step(state, day, bars, signals, limits=LIMITS, *, historical=False):
    """Reconcile one session. Only offline historical replay may substitute daily opens."""
    d = date.fromisoformat(day)
    if d.isoformat() != day or d.weekday() >= 5 or (state["day"] and day <= state["day"]):
        raise ValueError("日期必须是严格递增的交易日")
    pos = state["position"].copy() if state["position"] else None
    cash = state["cash"]
    trades, notes = [], []
    order = state.get("order")
    if order:
        code = order["code"]
        if code not in limits or state["day"] != order["day"]:
            raise ValueError("委托证券或信号日不符")
        if not historical:
            expected = prepare(state, {code: {"close": order["reference"]}}, limits)
            if expected != order or type(order["qty"]) is not int:
                raise ValueError("封存限价、股数或方向与原信号不一致")
        side, qty = order["side"], order["qty"]
        if side not in ("buy", "sell"):
            raise ValueError("未知方向")
        allowed = ((side == "buy" and not pos and qty % 100 == 0
                    and qty >= (200 if code.startswith("688") else 100))
                   or (side == "sell" and pos and pos["code"] == code
                       and pos["qty"] == qty and pos["day"] < day))
        trade = _fill(order, day, bars.get(code, {}), limits, historical) if allowed else None
        if trade and side == "buy":
            cost = _money(trade["gross"] + trade["fees"])
            if cost > min(20000, cash * .20):
                raise ValueError("资金不足")
            cash = _money(cash - cost)
            pos = dict(code=code, qty=qty, price=trade["price"], day=day, mark=trade["price"])
        elif trade:
            cash = _money(cash + trade["gross"] - trade["fees"])
            pos = None
        if trade:
            trades.append(trade)
        else:
            notes.append(f"{code} 未满足竞价证据、价格、资金或可卖条件，未记成交。")
    equity = cash
    unverified = False
    if pos:
        closing = bars.get(pos["code"], {}).get("close")
        if _positive(closing):
            pos["mark"] = _money(closing)
        else:
            unverified = True
            notes.append(f"{pos['code']} 缺收盘价，沿用上次估价。")
        equity = _money(cash + pos["mark"] * pos["qty"])
    peak = max(equity, state["peak"])
    drawdown = round(1 - equity / peak, 10)
    result = dict(day=day, capital=state["capital"], cash=cash, equity=equity, peak=peak,
                  drawdown=drawdown, max_drawdown=max(drawdown, state["max_drawdown"]),
                  total_return=round(equity / state["capital"] - 1, 10),
                  position=pos, pending=pick(day, signals, limits), trades=trades, notes=notes,
                  trade_count=state["trade_count"] + len(trades),
                  total_fees=_money(state["total_fees"] + sum(t["fees"] for t in trades)))
    if unverified:
        result["unverified"] = True
    result["order"] = prepare(result, bars, limits)
    if result["pending"] and not pos and not result["order"]:
        notes.append("信号缺收盘价或预算不足最低申报量，不报买单。")
    return result
