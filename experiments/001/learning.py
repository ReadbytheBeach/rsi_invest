"""只读复盘已配对的模拟成交，结果仅用于下一份开仓预案。"""

from datetime import date, timedelta
from decimal import Decimal
from math import isfinite


def review(day: str, trades: list[dict]) -> dict:
    """使用 portfolio.transactions 的累计流水，每个市场按最近 20 个自然日独立复盘。"""
    end = date.fromisoformat(day)
    start = end - timedelta(days=19)
    samples = {"沪深": [], "北交所": [], "港股通": []}
    for trade in trades:
        market = trade.get("market")
        if market not in samples or trade.get("side") != "卖出":
            continue
        rate = trade.get("return_rate")
        if type(rate) not in (int, float) or not isfinite(rate):
            continue
        try:
            sold = date.fromisoformat(trade["day"])
            confirmed = date.fromisoformat(trade["due"]) if market == "港股通" else sold
            if "entry_day" in trade and date.fromisoformat(trade["entry_day"]) > sold:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        if start <= confirmed <= end and sold <= confirmed:
            samples[market].append(Decimal(str(rate)))

    result = {}
    for market, values in samples.items():
        n = len(values)
        mean = sum(values) / n if n else None
        # 只在显示时舍入，微小正收益不触发收紧。
        threshold = .52 if n >= 5 and mean <= 0 else .50
        why = "样本不足 5 笔" if n < 5 else "平均净收益率非正" if mean <= 0 else "平均净收益率为正"
        reason = f"近 20 个自然日确认 {n} 笔，{why}，新开仓需上涨概率高于 {threshold:.0%}。"
        result[market] = dict(n=n, mean_return=float(mean) if n else None,
                              threshold=threshold, reason=reason)
    return result
