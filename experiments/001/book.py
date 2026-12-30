"""A-share price observations, corporate actions and a chronological paper replay."""

import csv
from datetime import datetime
import json
import math
from pathlib import Path
from statistics import mean

import charts
from fetch import CN, atomic
import ledger
import run

HERE = Path(__file__).resolve().parent
NAMES = {
    "002371.SZ": ("半导体设备", "北方华创"), "688981.SS": ("芯片制造", "中芯国际"),
    "688126.SS": ("半导体材料", "沪硅产业"), "002475.SZ": ("消费电子", "立讯精密"),
    "300024.SZ": ("机器人", "机器人"), "002230.SZ": ("大模型", "科大讯飞"),
    "600362.SS": ("原材料", "江西铜业"), "601088.SS": ("能源", "中国神华"),
    "688202.SS": ("AI 制药", "美迪西"),
}


def label(s):
    return " · ".join(NAMES[s])


def date_of(ts):
    return datetime.fromtimestamp(ts, CN).date().isoformat()


def records(folder):
    """Reconstruct split-date share units for sizing. Keep adjclose for comparisons."""
    bars = {}
    for s in NAMES:
        item, = json.loads((folder / f"{s}.json").read_bytes())["chart"]["result"]
        q = item["indicators"]["quote"][0]
        adj = item["indicators"]["adjclose"][0]["adjclose"]
        events = item.get("events") or {}
        splits = {date_of(x["date"]): x["numerator"] / x["denominator"]
                  for x in events.get("splits", {}).values()}
        dividends = {date_of(x["date"]): x["amount"] for x in events.get("dividends", {}).values()}
        prev = None
        for i, t in enumerate(item["timestamp"]):
            d = date_of(t)
            factor = math.prod(k for when, k in splits.items() if when > d)
            split = splits.get(d, 1)
            div = dividends.get(d, 0) * factor * split

            def price(key):
                x = q[key][i]
                return round(factor * x, 2) if x and x > 0 else None

            live = (q["volume"][i] or 0) > 0
            close = price("close") if live else None
            bars.setdefault(d, {})[s] = dict(open=price("open"), close=close,
                volume=q["volume"][i], prev_close=round((prev - div) / split, 2) if prev else None,
                adj=adj[i] if close else None, split=split, div=div,
                adj_open=(q["open"][i] * adj[i] / q["close"][i]
                          if close and adj[i] and q["open"][i] else None))
            if close:
                prev = close
    return dict(sorted(bars.items()))


def settle(state, d, bars, scores, *, historical=False):
    pos = state["position"]
    action = None
    if not historical and state.get("action_hold"):
        raise ValueError("需按公告核对股权登记、可卖股数、派息和红利税")
    if pos:
        bar = bars.get(pos["code"], {})
        ratio, div = bar.get("split", 1), bar.get("div", 0)
        if not historical and ratio == 1 and not div:
            quote = bar.get("auction") or {}
            reference = quote.get("prev_close")
            # 核验失败可能先清空开盘价。有效的当日参考价冲突仍需冻结到权益核清。
            same_day = bool(reference and quote.get("day") == d)
            if same_day and (reference != bar.get("prev_close") or
                             (state.get("order") and reference != state["order"]["reference"])):
                return dict(state, unverified=True, action_hold=True, pending=None, order=None,
                            trades=[], notes=["持仓竞价参考价与前收不符，核实权益变动前暂停。"])
            if not same_day or not bar.get("open") or quote.get("open") != bar["open"]:
                return dict(state, unverified=True, pending=None, order=None, trades=[],
                            notes=["持仓缺少可核对的开盘快照，暂停交易和估值。"])
        if ratio != 1 or div:
            if not historical:
                return dict(state, unverified=True, action_hold=True, pending=None, order=None,
                            trades=[], notes=["持仓发生权益变动，核实可售股数和净到账金额前暂停。"])
            qty = pos["qty"] * ratio
            if abs(qty - round(qty)) > 1e-6:
                raise ValueError("送转不足整股，需人工核对")
            credit = round(pos["qty"] * div, 2)
            pos = dict(pos, qty=round(qty), price=round(pos["price"] / ratio, 4),
                       mark=round((pos["mark"] - div) / ratio, 2))
            state = dict(state, cash=round(state["cash"] + credit, 2), position=pos)
            action = f"{pos['code']} 股份倍数 {ratio}，税前股息计入 {credit:.2f} 元"
    state = ledger.step(state, d, bars, scores, historical=historical)
    if action:
        state["notes"].append(action)
    return state


def change(bars, start, end):
    history = [d for d in bars if d <= end]
    period = [d for d in history if d >= start]
    prior = [d for d in history if d < start]
    result = {}
    for s in NAMES:
        last = bars[period[-1]].get(s, {}).get("adj") if period else None
        first = bars[prior[-1]].get(s, {}).get("adj") if prior else None
        result[s] = last / first - 1 if last and first else None
    return result


def replay(folder, out=HERE):
    signals = run.predict_daily(folder)
    bars = records(folder)
    state = ledger.initial()
    history, trades = [], []
    for d, p in signals.items():
        if d > run.END:
            break
        state = settle(state, d, bars[d], p, historical=True)
        history.append(state)
        trades.extend(state["trades"])
    if not history or history[-1]["day"] != run.END:
        raise ValueError("回放缺少尾日行情")
    with (out / "equity.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["day", "equity", "cash", "drawdown", "exposure", "pending", "cumulative_fees", "notes"])
        for row in history:
            w.writerow([row["day"], row["equity"], row["cash"], row["drawdown"],
                        (row["position"] or {}).get("code"), (row["pending"] or {}).get("code"),
                        row["total_fees"], " / ".join(row["notes"])])
    with (out / "trades.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(trades[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(trades)
    dates = [s["day"] for s in history]
    changes = change(bars, dates[0], dates[-1])
    reference = 0.2 * mean(v for v in changes.values() if v is not None)
    series = [(s["day"], s["equity"]) for s in history]
    image = charts.render(" ～ ".join([dates[0], dates[-1]]), series,
                          {label(k): v for k, v in changes.items()}, False, "历史回放")
    atomic(out / "equity.svg", image.encode())
    stats = {k: state[k] for k in ["equity", "total_return", "max_drawdown", "trade_count", "total_fees"]}
    stats.update(execution="historical_daily_proxy_v2", first=dates[0], last=dates[-1], sessions=len(history),
                 held_days=sum(x["position"] is not None for x in history),
                 benchmark_20pct=reference, mean_exposure=mean((s["equity"]-s["cash"])/s["equity"] for s in history))
    atomic(out / "replay.json", (json.dumps(stats, indent=2) + "\n").encode())
    return stats


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, required=True)
    print(replay(parser.parse_args().data_dir))
