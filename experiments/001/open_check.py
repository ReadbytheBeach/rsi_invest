"""沪深开盘价交叉核对。只修正内存副本，历史日期不联网。"""

from datetime import date, datetime, time
from functools import lru_cache
from http.client import HTTPException
import json
from math import isfinite, prod
from pathlib import Path
from urllib.request import Request, urlopen

import auction as quotes
import fetch

TICKERS = {s: t for t, s in quotes.TICKERS.items() if s in fetch.STOCKS}
URL = "https://hq.sinajs.cn/list=" + ",".join(TICKERS.values())
PENDING = "日线开盘价未通过核验，暂停使用该开盘价。"
CORRECTED = "日线开盘价越界，已用新浪收盘行情与两次腾讯竞价快照交叉核实。"


def _now():
    return datetime.now(fetch.CN)


@lru_cache(maxsize=1)
def _download(day):
    # 同批次最多一次外部请求。失败仅在本进程记忆，不写入历史证据。
    request = Request(URL, headers={"Referer": "https://finance.sina.com.cn/", "User-Agent": "Mozilla/5.0"})
    try:
        with urlopen(request, timeout=6) as response:
            if response.geturl() != URL:
                return None
            text = response.read(32768).decode("gb18030")
        return dict(source=URL, captured=_now().isoformat(), text=text)
    except (OSError, HTTPException, ValueError):
        return None


def _sina(cache, code, day, now):
    path = cache / "open-check" / day / "sina.json"
    if path.exists():
        packet = json.loads(path.read_bytes())
    elif day == str(now.date()) and now.time() >= time(15):
        packet = _download(day)
        if packet:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fetch.atomic(path, json.dumps(packet, ensure_ascii=False).encode())
    else:
        return None
    if not packet or packet["source"] != URL:
        return None
    captured = datetime.fromisoformat(packet["captured"])
    if (not captured.tzinfo or captured > _now()
            or str(captured.astimezone(fetch.CN).date()) != day):
        return None
    prefix = 'var hq_str_' + TICKERS[code] + '="'
    row, = [s[len(prefix):-2] for s in packet["text"].splitlines()
            if s.startswith(prefix) and s.endswith('";')]
    fields = row.split(",")
    stamp = datetime.strptime(fields[30] + fields[31], "%Y-%m-%d%H:%M:%S").replace(tzinfo=fetch.CN)
    if (fields[30] != day or stamp.time() < time(15) or stamp > captured
            or fields[32] != "00" or int(fields[8]) <= 0):
        return None
    return tuple(float(v) for v in fields[1:6])  # 开盘、前收、收盘、最高、最低


def _twice(cache, code, day, expected):
    stamps = set()
    for path in sorted((cache / "auction" / day).glob("??????.txt")):
        captured = datetime.strptime(day + path.stem, "%Y-%m-%d%H%M%S").replace(tzinfo=fetch.CN)
        quote = quotes.parse(path.read_bytes(), captured).get(code)
        if quote:
            if expected is None:
                expected = quote
            if any(quote[k] != expected[k] for k in ("day", "open", "prev_close", "volume", "upper", "lower")):
                return None
            stamps.add(quote["timestamp"])
    return expected if len(stamps) >= 2 else None


def _yahoo(folder, code, day):
    chart = json.loads((folder / (code + ".json")).read_bytes())["chart"]
    item, = chart["result"]
    meta = item["meta"]
    if (chart.get("error") or meta["symbol"] != code or meta["currency"] != "CNY"
            or meta["exchangeTimezoneName"] != "Asia/Shanghai"
            or meta["instrumentType"] != "EQUITY" or meta["dataGranularity"] != "1d"):
        raise ValueError("日线品种不符")
    def local_day(t):
        return str(datetime.fromtimestamp(t, fetch.CN).date())

    i, = [i for i, t in enumerate(item["timestamp"]) if local_day(t) == day]
    quote, = item["indicators"]["quote"]
    # 与 book.records 一致，历史数据换算回当时的股份单位。
    splits = (item.get("events") or {}).get("splits", {})
    factor = prod(s["numerator"] / s["denominator"] for s in splits.values() if local_day(s["date"]) > day)
    return tuple(quote[key][i] * factor for key in ("open", "close", "high", "low"))


def verified_bar(folder: Path, code: str, day: str, bar: dict, auction: dict | None) -> dict:
    """正常开盘原样返回。越界须两次竞价和当日独立行情一致，否则交易与评分均停用。"""
    invalid = dict(bar, open=None, adj_open=None, open_check=PENDING)
    try:
        now = _now()
        if code not in TICKERS or str(date.fromisoformat(day)) != day or day > str(now.date()):
            return invalid
        op, close, high, low = _yahoo(folder, code, day)
        if (not all(isfinite(x) and x > 0 for x in (op, close, high, low, bar["volume"]))
                or not low <= close <= high or bar["close"] != round(close, 2)
                or bar["open"] != round(op, 2)):
            return invalid
        if low <= op <= high:
            return bar.copy()
        if (bar.get("div") or bar.get("split", 1) != 1 or not isfinite(bar["adj"])
                or bar["adj"] <= 0 or (day == str(now.date()) and not auction)):
            return invalid
        cache = folder.parent.parent
        q = _twice(cache, code, day, auction)
        if not q or q["prev_close"] != bar["prev_close"]:
            return invalid
        opening = q["open"]
        expected = (opening, bar["prev_close"], bar["close"], round(high, 2), round(low, 2))
        if (not round(low, 2) <= opening <= round(high, 2) or opening != round(opening, 2)
                or _sina(cache, code, day, now) != expected):
            return invalid
        return dict(bar, open=opening, adj_open=opening * bar["adj"] / close, open_check=CORRECTED)
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, ArithmeticError):
        return invalid
