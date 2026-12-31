"""004.1 纯观察。输入为同一交易日双来源相符的 [开、高、低、收]，单位为分。"""

from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import mean

VERSION = "004.1"
PIN = "48548772053f8cbce4bfae7137a74951034461e13bd1f2a0a73ae80d15fa7506"
MINIMUM = 160


def load_pool():
    raw = Path(__file__).with_name("pool.json").read_bytes()
    if sha256(raw).hexdigest() != PIN:
        raise ValueError("名单发生变化，请核对版本")
    obj = json.loads(raw)
    groups = obj["groups"]
    codes = sorted([s for members in groups.values() for s in members] + obj["background"])
    if (
        len(groups) != 8
        or any(len(g) != 6 for g in groups.values())
        or len(set(codes)) != len(codes)
        or len(codes) != 199
        or not all(re.fullmatch(r"(6\d{5}\.SS|[03]\d{5}\.SZ)", s) for s in codes)
    ):
        raise ValueError("名单结构错误")
    return groups, codes


GROUPS, CODES = load_pool()
NAMES = {s: title for members in GROUPS.values() for s, title in members.items()}


def valid(bar):
    if len(bar) != 4 or any(type(x) is not int or x <= 0 for x in bar):
        return False
    o, h, low, c = bar
    return low < h and low <= min(o, c) <= max(o, c) <= h


def returns(bars):
    if not set(bars).issubset(CODES):
        raise ValueError("名单外代码")
    return {s: Fraction(bar[3] - bar[0], bar[0]) for s, bar in bars.items() if valid(bar)}


def select(bars):
    values = returns(bars)
    n = len(values)
    result = dict(valid=n, up=sum(x > 0 for x in values.values()), cutoff=None, picks=[])
    if n < MINIMUM:
        return result
    threshold = sorted(values.values())[(3 * n - 1) // 4]
    result["cutoff"] = float(threshold)
    candidates = []
    for group, names in GROUPS.items():
        peers = sorted(set(names) & values.keys())
        positive = sum(values[s] > 0 for s in peers)
        if len(peers) < 4 or positive * 2 <= len(peers):
            continue
        for s in sorted(peers, key=lambda c: (-values[c], c)):
            _, high, low, close = bars[s]
            if values[s] > 0 and values[s] >= threshold and 3 * (close - low) >= 2 * (high - low):
                candidates.append(
                    dict(
                        code=s,
                        group=group,
                        peers=peers,
                        up=positive,
                        move=float(values[s]),
                        location=(close - low) / (high - low),
                    )
                )
                break
    result["picks"] = sorted(candidates, key=lambda x: (-values[x["code"]], x["code"]))[:5]
    return result


def score(previous, following):
    """只比较上次实际选中的股票和当时在场的对照。缺失不替补、不移到另一日。"""
    moves = returns(following)
    scored = {}
    for item in previous["picks"]:
        code = item["code"]
        peers = [moves[s] for s in item["peers"] if s != code and s in moves]
        if code in moves and len(peers) >= 3:
            scored[code] = float(moves[code] - mean(peers))
    return scored
