"""Single-series, as-of rolling and non-overlapping large-order flow comparisons."""
from datetime import date
from decimal import Decimal
import json
import math
from pathlib import Path
import sys

WINDOWS = (1, 5, 20, 60, 120, 250, 500)


def _number(value):
    if value is None:
        return None
    if type(value) not in (int, float, Decimal) or not math.isfinite(value):
        raise ValueError("数值须有限，缺失请使用 null")
    return Decimal(str(value))


def analyze(*, as_of, sessions, kind, values, turnover=None):
    if kind not in ("amount", "direction") or (kind == "direction" and turnover is not None):
        raise ValueError("方向数据不能用于净额强度计算")
    if not isinstance(sessions, list) or not isinstance(values, list) or len(sessions) != len(values):
        raise ValueError("交易日与数据必须逐日对齐")
    if turnover is not None and (not isinstance(turnover, list) or len(turnover) != len(values)):
        raise ValueError("成交额与净额没有对齐")
    if as_of not in sessions or any(date.fromisoformat(d).isoformat() != d for d in sessions):
        raise ValueError("截止日必须在完整交易日历中，日期请用 YYYY-MM-DD")
    if any(a >= b for a, b in zip(sessions, sessions[1:])):
        raise ValueError("交易日须严格递增且不能重复")
    end = sessions.index(as_of) + 1
    amounts = [_number(v) for v in values[:end]]
    if kind == "direction" and any(v not in (None, -1, 0, 1) for v in amounts):
        raise ValueError("方向仅允许 1、0、-1 或 null")
    totals = [_number(v) for v in turnover[:end]] if turnover is not None else None

    def interval(length, skip=0):
        stop = max(0, end - skip)
        start = max(0, stop - length)
        series = amounts[start:stop]
        count = sum(v is not None for v in series)
        row = dict(expected=length, observed=count,
                   start=sessions[start] if len(series) == length else None,
                   end=sessions[stop-1] if stop else None)
        if count != length:
            return row
        row.update(in_days=sum(v > 0 for v in series), out_days=sum(v < 0 for v in series),
                   zero_days=series.count(0))
        if kind == "amount":
            total = sum(series)
            row["net"] = float(total)
            if totals is not None:
                denom = totals[start:stop]
                if all(v is not None and v > 0 and abs(f) <= v for f, v in zip(series, denom)):
                    row["net_share"] = float(total / sum(denom))
            if length > 1:
                peak = max(map(abs, series))
                remaining = [total - v for v in series if abs(v) == peak]
                row["without_peak"] = [float(min(remaining)), float(max(remaining))]
        return row

    result = {}
    inner = 0
    for n in WINDOWS:
        result[str(n)] = dict(current=interval(n), previous=interval(n, n),
                              outer=interval(n-inner, inner) if inner else None)
        inner = n
    return dict(as_of=as_of, kind=kind, windows=result)


if __name__ == "__main__":
    doc = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"), parse_float=Decimal)
    print(json.dumps(analyze(**doc), ensure_ascii=False, allow_nan=False, indent=2))
