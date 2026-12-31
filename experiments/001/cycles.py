"""沪深多周期离线回放。只读实验 001 的模型和委托函数，不读写前瞻模拟盘。"""

import argparse
import csv
from datetime import date
from decimal import Decimal as D, ROUND_HALF_UP
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import mean, median
import time
from urllib.request import Request, urlopen

import numpy as np

import ledger
import run

initial = {
    "sh000300": 2004,
    "sh000001": 2002,
    "sh600362": 2002,
    "sh601088": 2006,
    "sz002230": 2008,
    "sz002371": 2010,
    "sz002475": 2010,
    "sz300024": 2008,
    "sh688202": 2018,
    "sh688126": 2020,
    "sh688981": 2020,
}
expected = "4c3bdd5803759bf7eb4493e6e11e9cee5d31cdf814bd2891c3e74474344a5057"


def verify_inputs(root, fetch=False):
    """核对完整切片，只对历史字段计算摘要，不含接口附带的当前行情。"""
    folder = root / "qq"
    folder.mkdir(exist_ok=True, parents=True)
    h = sha256()
    for s, start in sorted(initial.items()):
        for y in range(start, 2026, 2):
            f = folder / f"{s}-{y}.json"
            if fetch and not f.exists():
                url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={s},day,{y}-01-01,{y + 1}-12-31,640,"
                with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as r:
                    data = json.load(r)["data"][s]["day"]
                f.write_text(json.dumps(dict(symbol=s, url=url, day=data), ensure_ascii=False))
                time.sleep(0.5)
            obj = json.loads(f.read_text())
            days = [x[0] for x in obj["day"]]
            if (
                obj["symbol"] != s
                or not 0 < len(days) < 640
                or days != sorted(set(days))
                or days[0] < str(y)
                or days[-1] >= str(y + 2)
                or any(date.fromisoformat(d).weekday() >= 5 for d in days)
            ):
                raise ValueError(f"日线区间错误 {s} {y}")
            h.update(json.dumps(obj["day"], sort_keys=True, separators=(",", ":")).encode())
    print("输入数据 SHA-256", h.hexdigest())
    if h.hexdigest() != expected:
        raise ValueError("历史数据与本次试验不同。请先核对来源、日期和公司行动，再独立复跑。")


policies = {
    "base": (0.50, False),
    "hold": (0.50, True),
    "wait": (0.52, False),
    "both": (0.52, True),
}


def read(root, code):
    out = {}
    for year in range(initial[code], 2026, 2):
        f = root / "qq" / f"{code}-{year}.json"
        obj = json.loads(f.read_text())
        assert obj["symbol"] == code
        for r in obj["day"]:
            assert r[0] not in out and min(map(float, r[1:6])) > 0
            out[r[0]] = r
    assert list(out) == sorted(out) and max(out) == "2025-12-31"
    return out


def prices(root):
    cal = read(root, "sh000001")
    index = {d: float(v[2]) for d, v in read(root, "sh000300").items()}
    assert list(index) == [d for d in cal if d >= min(index)]
    bars = {d: {} for d in cal}
    # Distributions while suspended, applied on the first available quote.
    extra = {("002230.SZ", "2015-04-28"): (1.5, 0.1, 0), ("601088.SS", "2017-09-01"): (1, 2.97, 0)}
    for code in run.STOCKS:
        rows = read(root, ("sh" if code.endswith("SS") else "sz") + code[:6])
        if code == "002230.SZ":
            extra[code, "2016-05-18"] = (1, 0.1, 0)
        last = None
        for d, r in rows.items():
            op, cl = map(float, r[1:3])
            assert float(r[4]) <= min(op, cl) <= max(op, cl) <= float(r[3])
            a = r[6]["FHcontent"] if len(r) > 6 else ""

            def units(tag):
                m = re.search(tag + r"([0-9.]+)", a)
                return float(m[1]) / 10 if m else 0

            split, div, gift = extra.get(
                (code, d), (1 + units("送") + units("转"), units("派"), units("送"))
            )
            ref = (last - div) / split if last else None
            bars[d][code] = dict(
                open=op,
                close=cl,
                volume=float(r[5]) * 100,
                prev_close=ledger._money(ref) if ref else None,
                change=cl / ref - 1 if ref else np.nan,
                split=split,
                div=div,
                gift=gift,
            )
            last = cl
    return bars, index


def train(bars, years=3, minimum=300, *, own_only=False):
    """每年仅用过去三年中已到期的标签拟合。缺上游历史时退回个股。"""
    days = list(bars)
    year = np.array([int(d[:4]) for d in days])
    scores = {d: {} for d in days if d >= "2010"}
    audits = []
    for code in run.STOCKS:

        def field(k):
            return np.array([bars[d].get(code, {}).get(k, np.nan) for d in days])

        op, div, ratio = map(field, ("open", "div", "split"))
        target = np.full(len(days), np.nan)
        target[:-2] = np.round(op[2:] * ratio[2:] + div[2:] - op[1:-1], 7)

        def features(sym):
            r = np.array([bars[d].get(sym, {}).get("change", np.nan) for d in days])
            missing = ~np.isfinite(r)
            r[np.flatnonzero(missing[:-1]) + 1] = np.nan  # 不跨缺失日计算涨跌幅
            return np.lib.stride_tricks.sliding_window_view(np.r_[np.nan, np.nan, r], 3)

        own = features(code)
        graph = np.hstack([own] + [features(k) for k in run.PARENTS[code]])
        for y in range(2010, 2026):
            complete = np.r_[year[2:] < y, False, False]
            usable = (year >= y - years) & complete & np.isfinite(target)
            for x in ((own,) if own_only else (graph, own)):
                ok = np.isfinite(x).all(1)
                good = usable & ok
                if good.sum() >= minimum:
                    fit = run.fit(x[good], (target[good] > 0).astype(float))
                    test = np.where(ok & (year == y))[0]
                    for i, p in zip(test, run.predict(fit, x[test]), strict=True):
                        scores[days[i]][code] = round(float(p), 12)
                    audits.append(
                        [
                            y,
                            code,
                            int(good.sum()),
                            days[np.where(good)[0][-1] + 2],
                            x.shape[1] // 3,
                            len(test),
                        ]
                    )
                    break
    return scores, audits


def fee(day, code, side, n, px, slip):
    """2010 年起的费率近似。早期沪市每股按一元面值，深市经手费计入佣金。"""

    def cents(x):
        return x.quantize(D(".01"), rounding=ROUND_HALF_UP)

    g = D(str(px)) * n
    stamp = (".001" if day < "2023-08-28" else ".0005") if side == "sell" else "0"
    if day < "2015-08-01":
        u = ".0005" if day < "2012-06-01" else ".000375" if day < "2012-09-01" else ".0003"
        transfer = D(n) * D(u) if code.endswith("SS") else D(0)
    else:
        transfer = g * D(".00002" if day < "2022-04-29" else ".00001")
    return float(
        max(D(5), cents(g * D(".0003")))
        + cents(g * D(slip))
        + cents(g * D(stamp))
        + cents(transfer)
    )


def replay(scores, bars, entry, patient, exclude=(), slip=".0005", start="2010", *,
           entry_days=None, plans=None):
    state = ledger.initial()
    records = []
    for d, scores_today in scores.items():
        if d < start:
            continue
        row = bars[d]
        limits = dict(ledger.LIMITS)
        if d < "2020-08-24":
            limits["300024.SZ"] = 10
        held, order = state["position"], state["order"]
        cash = state["cash"]
        dividend = 0
        if held and held["code"] in row:
            item = row[held["code"]]
            n = held["qty"]
            if item["div"] or item["split"] != 1:
                tax = 0.10 if d < "2013" else 0.20
                dividend = round(n * (item["div"] - tax * (item["gift"] + item["div"])), 2)
                cash = round(cash + dividend, 2)
                held["qty"] = round(n * item["split"])
                order = None
        tr = None
        if order and order["code"] in row:
            s = order["code"]
            tr = ledger._fill(order, d, row[s], limits, True)
            if tr and row[s]["volume"] < tr["qty"]:
                tr = None
            if tr:
                assert order["day"] < d
                qty = tr["qty"]
                charge = fee(d, s, tr["side"], qty, tr["price"], slip)
                if tr["side"] == "buy":
                    assert not held and qty % 100 == 0 and (not s.startswith("688") or qty >= 200)
                    if tr["gross"] + charge <= min(cash * 0.20, 20000):
                        cash = round(cash - tr["gross"] - charge, 2)
                        held = dict(code=s, qty=qty, day=d)
                    else:
                        tr = None
                else:
                    assert held["day"] < d and held["code"] == s and held["qty"] == qty
                    cash = round(cash + tr["gross"] - charge, 2)
                    held = None
        code = held["code"] if held else ""
        if held and code in row:
            held["mark"] = row[code]["close"]
        eq = round(cash + (held["qty"] * held["mark"] if held else 0), 2)
        p = {k: v for k, v in scores_today.items() if k not in exclude}
        if held and patient and p.get(code, 0) > 0.50:
            p = {code: p[code]}
        target = ledger.pick(d, p)
        if not held and target and target["probability"] <= entry:
            target = None
        state.update(position=held, cash=cash, day=d, pending=target)
        state["order"] = ledger.prepare(state, row, limits)
        # 明日委托按限价预留资金。若模拟成本上浮，不能用实际开盘价放宽预算。
        planned = state["order"]
        if planned and planned["side"] == "buy":
            q, price, sym = planned["qty"], planned["limit"], planned["code"]
            if ledger._money(q * price + fee(d, sym, "buy", q, price, slip)) > min(
                cash * 0.20, 20000
            ):
                state["order"] = None
        # 003 只可撤销本来能够提交的买单，不能改变持仓的退出或重写往日信号。
        buying = (state["order"] or {}).get("side") == "buy"
        if plans is not None:
            plans.append(state["order"]["code"] if buying else None)
        if buying and entry_days is not None and d not in entry_days:
            state["order"] = None
        records.append(
            dict(
                day=d,
                equity=eq,
                held=code,
                stale=int(bool(held) and code not in row),
                trade=tr["side"] if tr else "",
                cost=charge if tr else 0,
                div=dividend,
            )
        )
    return records


def turns(index, threshold=0.2):
    """先确认方向，之后只在反转当日出信号，不回填到极值日。"""
    hi = lo = next(iter(index.values()))
    mode = None
    for day, c in index.items():
        hi, lo = max(hi, c), min(lo, c)
        if mode != "up" and c >= lo * (1 + threshold):
            hi = lo = c
            mode = "up"
            yield day, mode
        elif mode != "down" and c <= hi * (1 - threshold):
            hi = lo = c
            mode = "down"
            yield day, mode


def analyze(books, index, threshold=0.2, window=60):
    dates = [r["day"] for r in books["base"]]
    eq = {k: [r["equity"] for r in rows] for k, rows in books.items()}
    eq["index"] = [index[d] for d in dates]
    prior = [d for d in index if d < dates[0]][-1]

    def interval(i, j):
        return {
            k: x[j] / (x[i] if i >= 0 else (index[prior] if k == "index" else 1e5)) - 1
            for k, x in eq.items()
        }

    events = []
    for d, side in turns(index, threshold):
        if d in dates:
            i = dates.index(d)
            if i + window < len(dates):
                events.append(
                    dict(date=d, side=side, until=dates[i + window], **interval(i, i + window))
                )
    annual = []
    start = -1
    for i, d in enumerate(dates):
        if i == len(dates) - 1 or dates[i + 1][:4] != d[:4]:
            annual.append(dict(year=int(d[:4]), **interval(start, i)))
            start = i
    stats = {}
    for k, rows in books.items():
        v = np.r_[1e5, eq[k]]
        dd = 1 - v / np.maximum.accumulate(v)
        stats[k] = dict(
            net=v[-1] / 1e5 - 1,
            dd=float(max(dd)),
            dd_day=dates[int(dd.argmax()) - 1],
            fees=round(sum(r["cost"] for r in rows), 2),
            trades=sum(bool(r["trade"]) for r in rows),
            cashdays=sum(not r["held"] for r in rows),
            stale=sum(r["stale"] for r in rows),
        )
    return dict(
        start=dates[0], end=dates[-1], days=len(dates), annual=annual, stats=stats, events=events
    )


def export(root, path, records):
    with (root / path).open("w", newline="") as f:
        writer = csv.DictWriter(f, list(records[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)


def filtered(index, scores, level):
    # Index conditions observed only at the close. No trades before the next session.
    signals = {}
    shifts = dict(turns(index, level))
    state = None
    for d in index:
        state = shifts.get(d, state)
        if d in scores:
            signals[d] = scores[d] if state == "up" else {}
    return signals


def report(events, variant):
    for side in ["up", "down"]:
        e = [r for r in events if r["side"] == side]
        if not e:
            continue
        for key in policies:
            ret = [r[key] for r in e]
            delta = [r[key] - r["base"] for r in e]
            yield dict(
                variant=variant,
                side=side,
                policy=key,
                n=len(e),
                beat=sum(x > 0 for x in delta),
                gain=sum(x > 0 for x in ret),
                mean=round(mean(ret) * 100, 4),
                median=round(median(ret) * 100, 4),
                mean_delta=round(mean(delta) * 100, 4),
                median_delta=round(median(delta) * 100, 4),
                min_delta=round(min(delta) * 100, 4),
                max_delta=round(max(delta) * 100, 4),
            )


def check(root, bars, index, scores):
    outcomes = []
    windows = []
    for variant, opts in [
        ("continuous", {}),
        ("fixed3", {"exclude": set(run.STOCKS) - {"601088.SS", "600362.SS", "002230.SZ"}}),
        ("fixed6", {"exclude": set(s for s in run.STOCKS if s.startswith("688")), "start": "2013"}),
        ("double_slip", {"slip": ".001"}),
        ("recent", {"start": "2022"}),
    ]:
        books = {k: replay(scores, bars, *v, **opts) for k, v in policies.items()}
        result = analyze(books, index)
        for k, t in result["stats"].items():
            outcomes.append(dict(variant=variant, policy=k, **t))
        if variant == "continuous":
            for level in (0.15, 0.20, 0.25):
                for horizon in (20, 60, 120):
                    events = analyze(books, index, level, horizon)["events"]
                    windows.extend(report(events, f"{int(level * 100)}_{horizon}"))
            events = result["events"]
            nonoverlap = []
            for e in events:
                if not nonoverlap or nonoverlap[-1]["until"] <= e["date"]:
                    nonoverlap.append(e)
            windows.extend(report(nonoverlap, "disjoint"))
            reset = []
            for e in events:
                ss = {d: p for d, p in scores.items() if e["date"] <= d <= e["until"]}
                assert len(ss) == 61
                reset.append(
                    dict(
                        date=e["date"],
                        side=e["side"],
                        **{
                            k: replay(ss, bars, *v)[-1]["equity"] / 1e5 - 1
                            for k, v in policies.items()
                        },
                    )
                )
            windows.extend(report(reset, "same_cash"))
            export(root, "reset.csv", reset)
        else:
            windows.extend(report(result["events"], variant))
    for level in (0.15, 0.20, 0.25):
        f = filtered(index, scores, level)
        t = analyze({k: replay(f, bars, *p) for k, p in policies.items()}, index)
        for k, v in t["stats"].items():
            outcomes.append(dict(variant=f"risk_off_{int(level * 100)}", policy=k, **v))
    export(root, "windows.csv", windows)
    export(root, "stress.csv", outcomes)
    return windows, outcomes


def main(root, fetch):
    verify_inputs(root, fetch)
    bars, index = prices(root)
    scores, audit = train(bars)
    books = {k: replay(scores, bars, *v) for k, v in policies.items()}
    s = analyze(books, index)
    for annual in s["annual"]:
        annual["n"] = sum(1 for a in audit if a[0] == annual["year"] and a[-1])
    export(root, "annual.csv", s["annual"])
    export(root, "turns.csv", s["events"])
    export(
        root, "history.csv", [dict(policy=k, **r) for k, records in books.items() for r in records]
    )
    export(
        root,
        "models.csv",
        [
            dict(zip(["year", "code", "samples", "last_label", "features_stocks", "scores"], a))
            for a in audit
        ],
    )
    s["windows"], s["stress"] = check(root, bars, index, scores)
    s["inputs_sha256"] = expected
    (root / "summary.json").write_text(json.dumps(s, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True, help="本次历史回放的专用目录")
    parser.add_argument("--fetch", action="store_true", help="仅下载缺失的公开历史切片")
    args = parser.parse_args()
    main(args.data_dir, args.fetch)
