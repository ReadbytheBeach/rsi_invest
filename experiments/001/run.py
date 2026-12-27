"""001 · 沪深 A 股次日开盘至再下一日开盘的方向预测。"""

import argparse
import csv
import hashlib
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

HERE = Path(__file__).resolve().parent
PARENTS = {
    "002371.SZ": ["600362.SS"],
    "688981.SS": ["002371.SZ", "601088.SS"],
    "688126.SS": ["002371.SZ"],
    "002475.SZ": ["688981.SS", "300024.SZ", "002230.SZ"],
    "300024.SZ": ["688126.SS", "002230.SZ", "600362.SS"],
    "002230.SZ": [],
    "600362.SS": ["601088.SS"],
    "601088.SS": [],
    "688202.SS": ["002230.SZ"],
}
EXTERNAL = {"002371.SZ": ["^SOX"]}
STOCKS = list(PARENTS)
SERIES = STOCKS + ["^SOX"]
MODELS = ("frequency", "own", "graph", "graph_sox", "all")
START, SPLIT, END = "2020-08-01", "2024-01-01", "2025-12-31"
L2 = 1.0


def parse(raw, symbol, end=END):
    chart = json.loads(raw)["chart"]
    if chart.get("error"):
        raise ValueError(chart["error"])
    row, = chart["result"]
    us = symbol == "^SOX"
    zone = "America/New_York" if us else "Asia/Shanghai"
    expected = dict(symbol=symbol, currency="USD" if us else "CNY",
                    instrumentType="INDEX" if us else "EQUITY",
                    exchangeTimezoneName=zone, dataGranularity="1d")
    for key, value in expected.items():
        if row["meta"][key] != value:
            raise ValueError(f"{symbol} {key} 校验失败")
    dates = [datetime.fromtimestamp(t, ZoneInfo(zone)).date() for t in row["timestamp"]]
    if (not dates or dates != sorted(set(dates)) or dates[0].isoformat() < START
            or dates[-1].isoformat() > end or any(d.weekday() >= 5 for d in dates)):
        raise ValueError(f"{symbol} 日期缺失、重复、乱序、周末或越界")
    indicators = row["indicators"]
    quote, = indicators["quote"]
    adjusted, = indicators["adjclose"]

    def valid(values):
        a = np.asarray(values, dtype=float)
        if a.shape != (len(dates),):
            raise ValueError(f"{symbol} 行情长度不符")
        return np.where(np.isfinite(a) & (a > 0), a, np.nan)

    adj = valid(adjusted["adjclose"])
    if us:
        return np.array(dates, dtype="datetime64[D]"), adj, None
    close = valid(quote["close"])
    adj[~np.isfinite(valid(quote["volume"]) + close)] = np.nan
    return np.array(dates, dtype="datetime64[D]"), adj, valid(quote["open"]) * adj / close


def load(data_dir, daily=False):
    series, audit = {}, {}
    end = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat() if daily else END
    for symbol in (STOCKS if daily else SERIES):
        path = data_dir / (symbol.lstrip("^") + ".json")
        raw = path.read_bytes()
        dates, close, opening = series[symbol] = parse(raw, symbol, end)
        audit[symbol] = dict(sha256=hashlib.sha256(raw).hexdigest(), rows=len(dates),
                             first=str(dates[0]), last=str(dates[-1]),
                             valid_closes=int(np.isfinite(close).sum()))
    dates = np.unique(np.concatenate([series[s][0] for s in STOCKS]))
    close, opening = np.full((2, len(dates), len(STOCKS)), np.nan)
    for i, symbol in enumerate(STOCKS):
        days, adj, op = series[symbol]
        idx = np.searchsorted(dates, days)
        close[idx, i], opening[idx, i] = adj, op
    sox_dates, sox, _ = series.get("^SOX", (None, None, None))
    return (dates, close, opening, sox_dates, sox), audit


def changes(close):
    # 每个窗口的最后一个收盘价属于信号日，三个单日变化按时间顺序排列。
    r = close[1:] / close[:-1] - 1
    return np.stack((r[:-2], r[1:-1], r[2:]), axis=-1)


def examples(dates, close, opening, us_dates, us_close):
    signal = dates[3:-2]
    # 美股收盘按纽约日期排列，当地同日收盘在中国收盘之后。
    latest = us_dates.searchsorted(signal, side="left") - 1
    us = np.full((len(signal), 1, 3), np.nan)
    ready = latest >= 3
    us[ready, 0] = changes(us_close)[latest[ready] - 3]
    us_asof = np.full_like(signal, np.datetime64("NaT"))
    us_asof[ready] = us_dates[latest[ready]]
    x = np.concatenate((changes(close)[:-2], us), axis=1)
    entry, exit_ = opening[4:-1], opening[5:]
    eligible = np.isfinite(x).all(axis=(1, 2))[:, None] & np.isfinite(entry) & np.isfinite(exit_)
    return x, (exit_ > entry).astype(float), eligible, us_asof


def fit(train, target, losses=None):
    mean, scale = train.mean(axis=0), train.std(axis=0)
    scale[scale == 0] = 1
    x = np.column_stack((np.ones(len(train)), (train - mean) / scale))
    w = np.zeros(x.shape[1])
    penalty = np.eye(len(w)) * L2
    penalty[0, 0] = 0
    for _ in range(50):
        logits = x @ w
        if losses is not None:
            losses.append(float(np.mean(np.logaddexp(0, logits) - target * logits)))
        p = 1 / (1 + np.exp(-logits))
        grad = x.T @ (p - target) + penalty @ w
        hessian = (x.T * (p * (1 - p))) @ x + penalty
        step = np.linalg.solve(hessian, grad)
        w -= step
        if np.max(np.abs(step)) < 1e-10:
            return dict(mean=mean.tolist(), scale=scale.tolist(), weights=w.tolist())
    raise RuntimeError("逻辑回归未收敛")


def predict(model, features):
    w = np.array(model["weights"])
    z = (features - model["mean"]) / model["scale"]
    return 1 / (1 + np.exp(-(w[0] + z @ w[1:])))


def features(x, symbols):
    return x[:, [SERIES.index(s) for s in symbols]].reshape(len(x), len(symbols) * 3)


def live_scores(dates, close, frozen):
    # 信号发布独立于评估样本，不查未来标签、交易量或其他组的输入。
    result = {str(day): {} for day in dates if str(day) >= SPLIT}
    x = changes(close)
    for symbol, model in frozen.items():
        f = features(x, model["inputs"])
        mask = np.isfinite(f).all(axis=1) & (dates[3:] >= np.datetime64(SPLIT))
        for day, p in zip(dates[3:][mask], predict(model, f[mask]), strict=True):
            result[str(day)][symbol] = round(float(p), 12)
    return result


def predict_daily(data_dir: Path) -> dict[str, dict[str, float]]:
    """读取已收盘日线及冻结的国内图，返回 T 日收盘后可产生的信号。"""
    frozen = json.loads((HERE / "results.json").read_text(encoding="utf-8"))["frozen_graph"]
    (dates, close, *_), _ = load(data_dir, daily=True)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    if now.hour < 15 and str(dates[-1]) == now.date().isoformat():
        dates, close = dates[:-1], close[:-1]
    return live_scores(dates, close, frozen)


def forecast(dates, close, opening, us_dates, us_close, progress=None, own=None):
    x, y, eligible, us_asof = examples(dates, close, opening, us_dates, us_close)
    signal, entry, exit_ = dates[3:-2], dates[4:-1], dates[5:]
    train_period = exit_ < np.datetime64(SPLIT)
    test_period = signal >= np.datetime64(SPLIT)
    counts, rows, frozen = {}, [], {}
    for i, symbol in enumerate(STOCKS):
        train = train_period & eligible[:, i]
        test = test_period & eligible[:, i]
        if not train.any() or not test.any():
            raise ValueError(f"{symbol} 没有有效训练集或测试集")
        counts[symbol] = {"train": int(train.sum()), "test": int(test.sum())}
        target = y[train, i]
        probs = [np.full(test.sum(), target.mean())]
        graph = [symbol] + PARENTS[symbol]
        variants = ([symbol], graph, graph + EXTERNAL.get(symbol, []), STOCKS)
        for name, inputs in zip(MODELS[1:], variants, strict=True):
            f = features(x, inputs)
            info = dict(symbol=symbol, model=name, samples=len(target))
            if progress:
                progress(info)
            losses = []
            model = fit(f[train], target, losses)
            if progress:
                progress(dict(info, loss=losses))
            probs.append(predict(model, f[test]))
            if name == "own" and own is not None:
                own[symbol] = dict(inputs=inputs, **model)
            if name == "graph":
                frozen[symbol] = dict(inputs=inputs, **model)
        for j, k in enumerate(np.flatnonzero(test)):
            rows.append((str(signal[k]), symbol, str(us_asof[k]), str(entry[k]),
                         str(exit_[k]), int(y[k, i]), *(round(float(p[j]), 12) for p in probs)))
    return sorted(rows), counts, frozen


def score(rows):
    if not rows:
        raise ValueError("没有可评价的配对样本")
    y = np.array([r[5] for r in rows])
    result = {"n": len(y), "signal_days": len({r[0] for r in rows})}
    for i, name in enumerate(MODELS, 6):
        p = np.array([r[i] for r in rows])
        result[name] = dict(brier=round(float(np.mean((p - y) ** 2)), 8),
                            accuracy=round(float(np.mean((p >= 0.5) == y)), 8))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--progress", action="store_true")
    args = parser.parse_args()
    inputs, audit = load(args.data_dir)
    def report(info):
        print(json.dumps(info), flush=True)
    own = {}
    rows, counts, frozen = forecast(*inputs, progress=report if args.progress else None, own=own)
    scores = {"overall": score(rows)}
    for year in ("2024", "2025"):
        scores[year] = score([r for r in rows if r[4].startswith(year)])
    by_stock = {s: score([r for r in rows if r[1] == s]) for s in STOCKS}
    dates, close, opening, *_ = inputs
    signals = live_scores(dates, close, frozen)
    graph_col = 6 + MODELS.index("graph")
    np.testing.assert_allclose([signals[r[0]][r[1]] for r in rows],
                               [r[graph_col] for r in rows], rtol=0, atol=1e-10)
    actual = {str(d): i for i, d in enumerate(dates)}
    returns = np.array([opening[actual[r[4]], STOCKS.index(r[1])] /
                        opening[actual[r[3]], STOCKS.index(r[1])] - 1 for r in rows])
    checks = dict(daily_days=len(signals), daily_signals=sum(map(len, signals.values())),
                  matched_graph=len(rows), abs_return_at_most_1e_6=int((abs(returns) <= 1e-6).sum()),
                  positive_at_most_1e_6=int(((returns > 0) & (returns <= 1e-6)).sum()))
    available = dict(train=int((dates[5:] < np.datetime64(SPLIT)).sum()),
                     test=int((dates[3:-2] >= np.datetime64(SPLIT)).sum()))
    result = dict(source=audit, parents=PARENTS, external=EXTERNAL, l2=L2,
                  union_days=len(dates), possible_days=available, counts=counts,
                  scores=scores, by_stock=by_stock, checks=checks, frozen_graph=frozen, frozen_own=own)
    with (HERE / "predictions.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["signal_date", "symbol", "sox_date", "entry_date", "exit_date",
                         "up", *MODELS])
        writer.writerows(rows)
    (HERE / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if not args.progress:
        print(json.dumps(scores, indent=2))


if __name__ == "__main__":
    main()
