"""两个独立的旁观指标，不接触模型、账户或交易流程。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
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
    data = json.loads(raw)["data"]
    if data["code"] != symbol[:6] or data["market"] != int(symbol.endswith(".SS")):
        raise ValueError("资金代码不匹配")
    result = {}
    for row in data["klines"]:
        day, net, _, _, large, extra = row.split(",")
        try:
            n, a, b = map(float, (net, large, extra))
        except ValueError:
            continue
        if all(map(math.isfinite, (n, a, b))) and math.isclose(n, a + b, rel_tol=1e-5, abs_tol=256):
            result[date.fromisoformat(day).isoformat()] = n
    return result


def request(item):
    symbol, kind, url = item
    result = {"url": url, "fetched": datetime.now(CN).isoformat(timespec="seconds")}
    try:
        raw = subprocess.run(
            ["curl", "-q", "-fsS", "--max-time", "7", "--max-filesize", "1500000", url],
            check=True, capture_output=True, timeout=8,
        ).stdout
        result["sha256"] = hashlib.sha256(raw).hexdigest()
        result["items"] = (headlines if kind == "headlines" else funds)(raw, symbol)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, IndexError, KeyError) as exc:
        result["error"] = type(exc).__name__
    return symbol, kind, result


def summarize(day, snapshot):
    output = {}
    for symbol in STOCKS:
        data = snapshot.get(symbol, {})
        selected = [r for r in data.get("headlines", {}).get("items", []) if r["day"] == day]
        net = data.get("funds", {}).get("items", {}).get(day)
        output[symbol] = dict(news=len(selected) if selected else None,
                              positive=sum(r["positive"] for r in selected) if selected else None,
                              negative=sum(r["negative"] for r in selected) if selected else None,
                              net=net)
    return output


def observe(day: str, cache: Path) -> dict:
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("日期应为 YYYY-MM-DD")
    jobs = [(s, key, url) for s in STOCKS for key, url in sources(s).items()]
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
