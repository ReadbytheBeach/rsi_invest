"""事后提出的减频对照。随机选择与行情、状态和未来收益无关。"""

import argparse
from contextlib import redirect_stdout
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

import study

cycles, rule, ledger = study.cycles, study.rule, study.ledger


def schedule(length):
    flags = np.random.default_rng(1231).integers(0, 2, size=(199, (length + 19) // 20))
    flags[:, 0] = 1
    return np.repeat(flags, 20, axis=1)[:, :length].astype(bool)


def compare(folder, baseline):
    with redirect_stdout(sys.stderr):
        cycles.verify_inputs(folder)
    if baseline["inputs_sha256"] != cycles.expected or baseline["version"] != rule.VERSION:
        raise ValueError("原实验版本或行情指纹不符")
    bars, _ = cycles.prices(folder)
    scores, _ = cycles.train(bars)
    days = list(scores)
    selective, previous = set(), None
    for day in days:
        current = ledger.pick(day, scores[day])
        if rule.pace(current, previous) in ("fast", "confirmed"):
            selective.add(day)
        previous = current
    results = {"pause": [], "joint": []}
    masks = schedule(len(days))
    for flags in masks:
        allowed = {d for d, flag in zip(days, flags, strict=True) if flag}
        for key, entries in (("pause", allowed), ("joint", allowed & selective)):
            account = cycles.replay(scores, bars, *cycles.policies["base"], entry_days=entries)
            metrics = study.book_stats(account)
            metrics.update(held=len(days) - metrics["cashdays"], allowed=len(allowed))
            results[key].append(metrics)
    output = dict(n=len(masks), calendar_sha256=hashlib.sha256(masks.tobytes()).hexdigest())
    for key, rows in results.items():
        target = baseline["books"][key]
        q = {
            k: np.quantile([v[k] for v in rows], [0.1, 0.5, 0.9]).tolist()
            for k in ["allowed", "held", "trades", "fees", "net", "dd"]
        }
        q["net_ge"] = sum(v["net"] >= target["net"] for v in rows)
        q["dd_le"] = sum(v["dd"] <= target["dd"] for v in rows)
        q["both"] = sum(v["net"] >= target["net"] and v["dd"] <= target["dd"] for v in rows)
        output[key] = q
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    base = json.loads(Path(__file__).with_name("summary.json").read_bytes())
    print(json.dumps(compare(args.cache, base), indent=2, allow_nan=False))
