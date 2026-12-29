"""盘后观察资讯与资金流向，不参与选股或交易。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time
import hashlib
import html
import json
import math
from pathlib import Path
import re
import subprocess
from zoneinfo import ZoneInfo

from run import STOCKS

CN = ZoneInfo("Asia/Shanghai")
POSITIVE = ("上涨", "增长", "增持", "中标", "扭亏", "净流入", "创新高", "回购", "预增")
NEGATIVE = ("下跌", "下降", "减持", "亏损", "处罚", "净流出", "创新低", "预减", "违约")


def sources(symbol):
    code, market = symbol.split(".")
    prefix = "sh" if market == "SS" else "sz"
    return {
        "headlines": "https://vip.stock.finance.sina.com.cn/corp/go.php/"
                     f"vCB_AllNewsStock/symbol/{prefix}{code}.phtml",
        "ths_flow": f"https://profile.10jqka.com.cn/{code}/funds/",
        "funds": "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get?"
                 f"lmt=10&klt=101&secid={int(market == 'SS')}.{code}"
                 "&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56",
    }


def headlines(raw, symbol):
    text = html.unescape(raw.decode("gb18030", errors="replace"))
    title = re.search(r"<title>(.*?)</title>", text, flags=re.I | re.S)
    if not title or symbol[:6] not in title[1]:
        raise ValueError("新闻代码不匹配")
    listing = text.split('class="datelist"', 1)[1].split("</div>", 1)[0]
    pattern = r"""(\d{4}-\d\d-\d\d)\s+(\d\d:\d\d)\s*<a\b[^>]*href=['"](https?://[^'"]+)['"][^>]*>(.*?)</a>"""
    found = {}
    for day, clock, url, label in re.findall(pattern, listing, flags=re.I | re.S):
        name = re.sub("<[^>]*>", "", label).strip()
        if not name:
            continue
        key = hashlib.sha256(name.encode()).hexdigest()
        found[(day, key)] = dict(day=day, clock=clock, url=url, digest=key,
                                 positive=any(w in name for w in POSITIVE),
                                 negative=any(w in name for w in NEGATIVE))
    if not found:
        raise ValueError("新闻列表缺失")
    return list(found.values())


def funds(raw, symbol):
    packet = json.loads(raw)
    if not isinstance(packet, dict) or packet.get("rc", 0):
        raise ValueError("资金接口状态异常")
    data = packet["data"]
    if data["code"] != symbol[:6] or data["market"] != int(symbol.endswith(".SS")):
        raise ValueError("资金代码不匹配")
    result, disputed = {}, set()
    if not isinstance(data["klines"], list):
        raise ValueError("资金记录格式异常")
    for row in data["klines"]:
        if not isinstance(row, str):
            raise ValueError("资金记录格式异常")
        day, net, _, _, large, extra = row.split(",")
        try:
            n, a, b = map(float, (net, large, extra))
        except ValueError:
            continue
        if all(map(math.isfinite, (n, a, b))) and math.isclose(n, a + b, rel_tol=1e-5, abs_tol=256):
            day = date.fromisoformat(day).isoformat()
            if result.setdefault(day, n) != n:
                disputed.add(day)
    return {d: n for d, n in result.items() if d not in disputed}


def ths_flow(raw, symbol):
    """只取同花顺历史表的大单方向，不与其他来源的金额拼接。"""
    text = re.sub(r"<!--.*?-->", "", raw.decode("utf-8"), flags=re.S)
    title = re.search(r"<title>(.*?)</title>", text, re.I | re.S)
    if symbol not in STOCKS or not title or f"({symbol[:6]})资金流向" not in title[1]:
        raise ValueError("同花顺代码不匹配")
    header = ["日期", "收盘价", "涨跌幅", "资金净流入", "5日主力净额", "大单(主力)", "中单", "小单"]
    tables = re.findall(r"""<table\b[^>]*\bclass=["']m_table_3["'][^>]*>(.*?)</table>""", text, re.I | re.S)
    if not tables:
        raise ValueError("历史资金表缺失")
    amounts, rejected = {}, set()
    for table in tables:
        labels = re.findall(r"<th\b[^>]*>(.*?)</th>", table, re.I | re.S)
        if [x.strip() for x in labels] != header + ["净额", "净占比"] * 3:
            raise ValueError("资金表口径变化")
        for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, re.I | re.S):
            cells = re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.I | re.S)
            if not cells:
                continue
            day = date.fromisoformat(cells[0].strip()).isoformat()
            if len(cells) != 11 or not cells[6].strip().endswith("%"):
                rejected.add(day)
                continue
            try:
                total, large, medium, small = (float(cells[i]) for i in (3, 5, 7, 9))
                share = float(cells[6].strip()[:-1])
            except ValueError:
                rejected.add(day)
                continue
            # 页面有重复表格。大单净额须一致，三档加总允许末位四舍五入。
            if (not all(map(math.isfinite, (total, large, medium, small, share)))
                    or abs(share) > 100 or large * share < 0 or (large == 0 and share != 0)
                    or abs(total - (large + medium + small)) > .020001):
                rejected.add(day)
                continue
            if amounts.setdefault(day, large) != large:
                rejected.add(day)
    return {d: (n > 0) - (n < 0) for d, n in amounts.items() if d not in rejected}


def on_time(day, record):
    try:
        completed = datetime.fromisoformat(record["completed"])
        if completed.tzinfo is None:
            return False
        at = completed.astimezone(CN)
        return str(at.date()) == day and time(15) <= at.time() < time(19)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def request(item):
    symbol, kind, url = item
    result = {"url": url, "fetched": datetime.now(CN).isoformat(timespec="seconds")}
    try:
        raw = subprocess.run(
            ["curl", "-q", "-fsS", "--max-time", "7", "--max-filesize", "1500000", url],
            check=True, capture_output=True, timeout=8,
        ).stdout
        result["sha256"] = hashlib.sha256(raw).hexdigest()
        parser = {"headlines": headlines, "funds": funds, "ths_flow": ths_flow}[kind]
        result["items"] = parser(raw, symbol)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, IndexError, KeyError) as exc:
        result["error"] = type(exc).__name__
    result["completed"] = datetime.now(CN).isoformat(timespec="seconds")
    return symbol, kind, result


def summarize(day, snapshot):
    output = {}
    for symbol in STOCKS:
        data = snapshot.get(symbol, {})
        selected = [r for r in data.get("headlines", {}).get("items", []) if r["day"] == day]
        east = data.get("funds", {})
        net = east.get("items", {}).get(day)
        if "completed" in east and not on_time(day, east):
            net = None
        output[symbol] = dict(news=len(selected) if selected else None,
                              positive=sum(r["positive"] for r in selected) if selected else None,
                              negative=sum(r["negative"] for r in selected) if selected else None,
                              net=net)
        if "ths_flow" in data:
            record = data["ths_flow"]
            direction = record.get("items", {}).get(day) if on_time(day, record) else None
            output[symbol]["ths_flow"] = direction if type(direction) is int and direction in (-1, 0, 1) else None
    return output


def observe(day: str, cache: Path, *, trading=True) -> dict:
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("日期应为 YYYY-MM-DD")
    jobs = [(s, key, url) for s in STOCKS for key, url in sources(s).items()
            if key != "ths_flow" or trading]
    snapshot = {s: {} for s in STOCKS}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for symbol, key, result in pool.map(request, jobs):
            snapshot[symbol][key] = result
    try:
        folder = cache / "observations"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        name = datetime.now(CN).strftime("%Y%m%dT%H%M%S.%f")
        (folder / f"{name}.json").write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    except OSError:
        pass
    return summarize(day, snapshot)
