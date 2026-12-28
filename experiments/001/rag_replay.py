"""把历史预测和已核对的纸面回放分开索引。检索方须先按 available 限定可见日期。"""

from collections import Counter
import csv
from datetime import date
from decimal import Decimal, InvalidOperation
import math
from pathlib import Path

PREFIX = "experiments/001"
NAMES = {
    "002371.SZ": "北方华创", "688981.SS": "中芯国际", "688126.SS": "沪硅产业",
    "002475.SZ": "立讯精密", "300024.SZ": "机器人", "002230.SZ": "科大讯飞",
    "600362.SS": "江西铜业", "601088.SS": "中国神华", "688202.SS": "美迪西",
}


def _rows(folder, name):
    with (folder / name).open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            row["_source"] = f"{PREFIX}/{name}#L{reader.line_num}"
            yield row


def _days(*days):
    return all("2024-01-01" <= d <= "2025-12-31" and date.fromisoformat(d).isoformat() == d
               and date.fromisoformat(d).weekday() < 5 for d in days) and all(
        a < b for a, b in zip(days, days[1:]))


def _forecast(row):
    code, day, entry, exit_day = (row[k] for k in ("symbol", "signal_date", "entry_date", "exit_date"))
    if code not in NAMES or not _days(day, entry, exit_day) or row["up"] not in {"0", "1"}:
        return None
    prob, up = float(row["graph"]), int(row["up"])
    if not 0 <= prob <= 1:
        return None
    text = (f"历史预测 {NAMES[code]} {code}，{day} 信号，产业图上涨概率 {prob:.3%}。"
            f"{entry} 至 {exit_day} 复权开盘价{'上涨' if up else '未上涨'}，仅为方向标签。")
    return dict(id=f"forecast:{code}:{day}", kind="forecast", code=code, day=day,
                available=exit_day, prob=prob, up=up, text=text, sources=[row["_source"]])


def _amount(trade):
    qty, price = int(trade["qty"]), Decimal(trade["price"])
    gross, fees = Decimal(trade["gross"]), Decimal(trade["fees"])
    parts = [Decimal(trade[k]) for k in ("commission", "transfer", "stamp", "slippage")]
    if (trade["source"] != "daily_proxy" or qty <= 0 or price <= 0 or gross != qty * price
            or not all(x.is_finite() and x >= 0 for x in parts + [gross]) or sum(parts) != fees):
        raise ValueError("成交额或费用无法复核")
    return gross, fees


def _pair(buy, sell, equity, index, forecast):
    code, day, entry, exit_day = buy["code"], buy["signal_day"], buy["day"], sell["day"]
    if (code not in NAMES or sell["code"] != code or buy["qty"] != sell["qty"]
            or not _days(day, entry, exit_day) or index[entry] != index[day] + 1
            or index[exit_day] != index[sell["signal_day"]] + 1):
        return None
    gross, buy_fee = _amount(buy)
    proceeds, sell_fee = _amount(sell)
    cost = gross + buy_fee
    pnl = proceeds - sell_fee - cost
    window = equity[index[day]:index[exit_day] + 1]
    first, last = window[0], window[-1]
    cash, paid = Decimal(first["cash"]), Decimal(first["cumulative_fees"])
    if (first["exposure"] or first["pending"] != code or last["exposure"]
            or cash != Decimal(first["equity"]) or cash + pnl != Decimal(last["equity"])):
        return None
    # 每个持仓日和退出日逐项对账。送转、派息或额外现金流均不作简单价差归因。
    for r in window[1:]:
        sold = r["day"] == exit_day
        if (any(k in r["notes"] for k in ("股份倍数", "股息", "分红", "派息", "送股", "送转", "除权", "转增"))
                or r["exposure"] != ("" if sold else code)
                or Decimal(r["cash"]) != (cash + pnl if sold else cash - cost)
                or Decimal(r["cumulative_fees"]) != paid + buy_fee + (sell_fee if sold else 0)):
            return None
    sources = [buy["_source"], sell["_source"], *(r["_source"] for r in window)]
    prob = None
    if forecast and forecast["available"] <= exit_day:
        prob = forecast["prob"]
        sources.extend(forecast["sources"])
    label = f"产业图上涨概率 {prob:.3%}" if prob is not None else "无配对预测概率"
    text = (f"历史模拟回放 {NAMES[code]} {code}，{day} 信号，{label}。"
            f"{entry} 买入，{exit_day} 卖出，扣双边费用后净盈亏 {pnl:+.2f} 元，"
            f"按含费买入成本计算的收益率 {pnl / cost:+.3%}。")
    return dict(id=f"replay:{code}:{day}:{exit_day}", kind="replay", code=code, day=day,
                available=exit_day, prob=prob, pnl=float(pnl), rate=float(pnl / cost),
                text=text, sources=sources)


def replay_documents(folder: Path) -> list[dict]:
    """只读实验目录或项目根目录。逐股预测与持仓时长可能不同的交易各自成文。"""
    if (folder / PREFIX).is_dir():
        folder = folder / PREFIX
    predictions = list(_rows(folder, "predictions.csv"))
    multiplicity = Counter((p["symbol"], p["signal_date"]) for p in predictions)
    docs, lookup = [], {}
    for row in predictions:
        k = row["symbol"], row["signal_date"]
        if multiplicity[k] != 1:
            continue
        try:
            doc = _forecast(row)
        except (ValueError, TypeError, KeyError):
            continue
        if doc:
            docs.append(doc)
            lookup[k + (row["entry_date"],)] = doc
    equity = list(_rows(folder, "equity.csv"))
    trades = list(_rows(folder, "trades.csv"))
    index = {row["day"]: i for i, row in enumerate(equity)}
    if (len(index) != len(equity) or list(index) != sorted(index)
            or any(a["day"] >= b["day"] for a, b in zip(trades, trades[1:]))):
        return docs
    for buy, sell in zip(trades, trades[1:]):
        if buy["side"] != "buy" or sell["side"] != "sell":
            continue
        forecast = lookup.get((buy["code"], buy["signal_day"], buy["day"]))
        try:
            pair = _pair(buy, sell, equity, index, forecast)
        except (ValueError, TypeError, KeyError, InvalidOperation):
            continue
        if pair and math.isfinite(pair["pnl"]) and math.isfinite(pair["rate"]):
            docs.append(pair)
    return docs
