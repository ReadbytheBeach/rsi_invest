"""003.1 · 历史复验，输入仅为实验 001 已封存切片。"""

import argparse
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "001"))
import cycles  # noqa: E402
import ledger  # noqa: E402
import shadow003 as rule  # noqa: E402


def score_blocks(blocks):
    result = rule.counts(blocks)
    table = np.array(
        [
            [int(state == mode and outcome in ("bad", "other")) for mode in ("paused", "active")]
            + [int(outcome == "bad")]
            for _, state, outcome in blocks
        ]
    )
    if not (len(table) >= 4 and result["paused"]["n"] and result["active"]["n"]):
        return result
    paused, active = result["paused"], result["active"]
    result["difference"] = paused["bad"] / paused["n"] - active["bad"] / active["n"]
    rng = np.random.default_rng(1231)
    size = len(table)
    first = rng.integers(0, size - 3, size=(2000, (size + 3) // 4))
    idx = (first[:, :, None] + np.arange(4)).reshape(2000, -1)[:, :size]
    flags = table[:, :2]
    counts = flags[idx].sum(axis=1)
    bad = (flags * table[:, 2:])[idx].sum(axis=1)
    ok = counts.min(axis=1) > 0
    result["resamples"] = int(ok.sum())
    if ok.any():
        rates = bad[ok] / counts[ok]
        result["interval"] = np.quantile(rates[:, 0] - rates[:, 1], [0.025, 0.975]).tolist()
    return result


def book_stats(rows, initial=100000.0):
    eq = np.array([initial] + [r["equity"] for r in rows])
    return dict(
        net=float(eq[-1] / initial - 1),
        dd=float((1 - eq / np.maximum.accumulate(eq)).max()),
        trades=sum(bool(r["trade"]) for r in rows),
        fees=round(sum(r["cost"] for r in rows), 2),
        stale=sum(r["stale"] for r in rows),
        cashdays=sum(not r["held"] for r in rows),
        final_held=bool(rows[-1]["held"]),
    )


def match_rounds(rows, plans, labels, eligible):
    rounds = []
    holding = None
    unfilled = 0
    for i, row in enumerate(rows):
        if i and plans[i - 1] and row["trade"] != "buy":
            unfilled += 1
        if row["trade"] == "buy":
            if not i or plans[i - 1] != row["held"] or holding:
                raise ValueError("买入时序不符")
            holding = labels[i - 1] == "wait", rule.cents(rows[i - 1]["equity"])
        if row["trade"] == "sell":
            wait, before = holding
            rounds.append((wait, rule.cents(row["equity"]) - before))
            holding = None
    blocked = sum(
        bool(c) and not row["held"] and not plan
        for row, plan, c in zip(rows, plans, eligible, strict=True)
    )
    return dict(
        **rule.attribution(rounds),
        unfilled=unfilled,
        open=int(holding is not None),
        pending=int(bool(plans[-1])),
        blocked=blocked,
    )


def run_once(scores, own, bars, slip):
    days = list(scores)
    if days != list(own):
        raise ValueError("对照日历不一致")
    plans = []

    def replay(signals, **options):
        return cycles.replay(signals, bars, *cycles.policies["base"], slip=slip, **options)

    original = replay(scores, plans=plans)
    control = replay(own)
    points = [
        None if a["stale"] or b["stale"] else (rule.cents(a["equity"]), rule.cents(b["equity"]))
        for a, b in zip(original, control, strict=True)
    ]
    modes = rule.regimes(points)
    blocks = list(rule.segments(points, modes))
    candidates = [ledger.pick(d, scores[d]) for d in days]
    labels, slow, selective, admitted = [], set(), set(), set()
    previous, last = None, "active"
    for d, current, mode in zip(days, candidates, modes, strict=True):
        label = rule.pace(current, previous)
        labels.append(label)
        if current and previous and current["code"] == previous["code"]:
            slow.add(d)
        if label in ("fast", "confirmed"):
            selective.add(d)
        # 证据不足时保留基线政策，已判暂停且有估值缺口时沿用上次决定。
        if mode is not None:
            last = mode
        if last == "active":
            admitted.add(d)
        previous = current
    books = dict(
        fast=original,
        slow=replay(scores, entry_days=slow),
        pace=replay(scores, entry_days=selective),
        pause=replay(scores, entry_days=admitted),
        joint=replay(scores, entry_days=selective & admitted),
    )
    result = dict(
        books={k: book_stats(v) for k, v in books.items()},
        control=book_stats(control),
        edge=score_blocks(blocks),
        pace=match_rounds(original, plans, labels, candidates),
        sessions=len(days),
        paused_days=modes.count("paused"),
        unavailable_days=modes.count(None),
        start=days[0],
        end=days[-1],
    )
    mid = next(i for i, d in enumerate(days) if d >= "2018")
    for name, left, right in (("early", 0, mid), ("late", mid, len(days))):
        segment = [b for b in blocks if left <= b[0] and b[0] + rule.HORIZON < right]
        result[name] = dict(
            books={
                k: book_stats(v[left:right], v[left - 1]["equity"] if left else 100000.0)
                for k, v in books.items()
            },
            edge=score_blocks(segment),
        )
    result["annual"] = {}
    for year in range(2010, 2026):
        i = next(i for i, d in enumerate(days) if d.startswith(str(year)))
        j = max(j for j, d in enumerate(days) if d.startswith(str(year)))
        result["annual"][str(year)] = {
            k: v[j]["equity"] / (v[i - 1]["equity"] if i else 100000.0) - 1
            for k, v in books.items()
        }
    return result


def verdict(result):
    accounts = result["books"]
    base = accounts["fast"]
    halves = (result["early"], result["late"])
    pause = (
        result["edge"].get("interval", [0])[0] > 0
        and all(h["edge"].get("difference", 0) > 0 for h in halves)
        and accounts["pause"]["net"] > base["net"]
        and accounts["pause"]["dd"] <= base["dd"]
    )
    pace = (
        all(
            h["books"]["pace"]["net"] > h["books"][key]["net"]
            for h in halves
            for key in ("fast", "slow")
        )
        and accounts["pace"]["dd"] <= base["dd"]
    )
    return dict(pause=pause, pace=pace)


def study(folder):
    with redirect_stdout(sys.stderr):
        cycles.verify_inputs(folder)
    bars, _ = cycles.prices(folder)
    scores, training = cycles.train(bars)
    own, own_training = cycles.train(bars, own_only=True)
    if any(int(r[3][:4]) >= r[0] for r in training + own_training):
        raise ValueError("训练标签越界")
    result = run_once(scores, own, bars, ".0005")
    stress = run_once(scores, own, bars, ".001")
    result["pass"] = verdict(result)
    stress["pass"] = verdict(stress)
    result.update(version=rule.VERSION, inputs_sha256=cycles.expected, double_slip=stress)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    print(json.dumps(study(args.cache), ensure_ascii=False, indent=2, allow_nan=False))
