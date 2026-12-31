"""巨潮公告标题观测。只提供次日新开仓的风险证据，未检查的股票不作推断。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import bj

CN = ZoneInfo("Asia/Shanghai")
INDEX = "https://www.cninfo.com.cn/new/data/szse_stock.json"
SEARCH = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
REFERER = "https://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search"
NAMES = {
    "002371.SZ": "北方华创", "688981.SS": "中芯国际", "688126.SS": "沪硅产业",
    "002475.SZ": "立讯精密", "300024.SZ": "机器人", "002230.SZ": "科大讯飞",
    "600362.SS": "江西铜业", "601088.SS": "中国神华", "688202.SS": "美迪西",
    "920593.BJ": "鼎智科技", "920185.BJ": "贝特瑞",
}
HAZARD = "自然灾害|灾害|地震|洪灾|洪水|暴雨|台风|火灾|爆炸|泥石流|山洪|内涝|水灾|雪灾|受灾"
UNCERTAIN = ("解除|恢复|复产|复工|澄清|更正|撤销|演练|预案|保险|捐赠|防范|未受|未发生|未造成|"
             "不涉及|无影响|无重大|可能|拟被|传闻|未被|不受|未遭|不存在|未对|未影响|进展|预警")


def classify(title):
    """空字符串为未命中，None 为疑似或相互矛盾，其他为明确风险类别。"""
    if not re.search(f"{HAZARD}|不可抗力|停产|停业|安全事故", title):
        return ""
    if re.search(UNCERTAIN, title):
        return None
    if re.search("被责令.{0,6}停[产业]|收到.{0,10}责令停[产业]|责令停[产业]整治决定", title):
        return "责令停产停业风险"
    if re.search("因不可抗力|遭遇不可抗力|遭受不可抗力|受不可抗力.{0,8}影响|发生不可抗力", title):
        return "不可抗力风险"
    if re.search(f"(发生|遭受|遭遇|受到|受|因).{{0,12}}({HAZARD})|厂区受灾|发生.{0,6}安全事故", title):
        return "灾害事故风险"
    return None


def get(url, form=None):
    args = ["curl", "-q", "-fsS", "--max-time", "5", "--max-filesize", "2500000",
            "--referer", REFERER, url]
    if form:
        args.extend(["--data", urlencode(form)])
    raw = subprocess.run(args, check=True, capture_output=True, timeout=7).stdout
    return json.loads(raw), sha256(raw).hexdigest()


def inspect_rows(code, org, payload, start, observed):
    count = payload["totalAnnouncement"]
    rows = payload["announcements"]
    if count == 0 and rows is None:
        rows = []
    if (not isinstance(rows, list) or payload["hasMore"] is not False
            or type(count) is not int or len(rows) != count or count != payload["totalRecordNum"]):
        raise ValueError("结果缺页")
    evidence, events, seen = [], [], set()
    for row in rows:
        when = datetime.fromtimestamp(row["announcementTime"] / 1000, CN)
        day, aid = when.date().isoformat(), row["announcementId"]
        url = row["adjunctUrl"]
        title = row["announcementTitle"]
        if (row["secCode"] != code[:6] or row["orgId"] != org or row["secName"] != NAMES[code]
                or when.date() < start or when > observed or not re.fullmatch("[0-9]+", aid)
                or aid in seen or url.lower() != f"finalpage/{day}/{aid}.pdf"
                or not isinstance(title, str) or not title.strip()):
            raise ValueError("代码、标题、日期或链接不确定")
        seen.add(aid)
        kind = classify(re.sub(r"\s+|<[^>]*>", "", title))
        source = "https://static.cninfo.com.cn/" + url
        evidence.append(dict(day=day, source=source, title_sha256=sha256(title.encode()).hexdigest(),
                             kind=kind))
        if kind:
            events.append(dict(code=code, kind=kind, day=day, source=source))
    if any(item["kind"] is None for item in evidence):
        return None, evidence
    return events, evidence


ERRORS = (OSError, subprocess.SubprocessError, TypeError, ValueError, KeyError, OverflowError, AttributeError)


def observe(day: str, cache: Path) -> dict:
    now = datetime.now(CN)
    names = [code for code in NAMES if code not in bj.NAMES or not bj.paused(now.date())]
    result = dict(day=day, observed_at=now.isoformat(), checked=[], events=[], unknown=list(names))
    today = now.date()
    if day != today.isoformat():
        return dict(result, reason="只接受当日截点前的实时观测")
    start = today - timedelta(days=6)
    cutoff = datetime.combine(today, time(18, 45), CN)
    if now >= cutoff:
        return dict(result, reason="只接受当日截点前的实时观测")
    try:
        index, index_hash = get(INDEX)
        issuers = index["stockList"]
        if not isinstance(issuers, list):
            raise ValueError("证券目录不可用")
    except ERRORS:
        return dict(result, reason="证券目录未核实")

    def read(code):
        try:
            org, = [item["orgId"] for item in issuers if item["code"] == code[:6]
                    and item["zwjc"] == NAMES[code] and item["category"] == "A股"]
            if not re.fullmatch("[a-zA-Z0-9]+", org):
                raise ValueError("发行人标识无效")
            form = dict(pageNum=1, pageSize=30, column="szse", tabName="fulltext",
                        stock=code[:6] + "," + org, seDate=f"{start}~{day}", isHLtitle="false",
                        plate="", searchkey="", secid="", category="", trade="", sortName="", sortType="")
            data, digest = get(SEARCH, form)
            observed = datetime.now(CN)
            if observed >= cutoff:
                raise ValueError("已过截点")
            events, proof = inspect_rows(code, org, data, start, observed)
            return events, dict(fetched=observed.isoformat(), response_sha256=digest,
                                issuer=org, items=proof)
        except ERRORS as exc:
            return None, {"unknown": type(exc).__name__}

    proof = dict(index=INDEX, index_sha256=index_hash, query=SEARCH, window_start=str(start), issuers={})
    with ThreadPoolExecutor(max_workers=3) as pool:
        for code, (events, record) in zip(names, pool.map(read, names), strict=True):
            proof["issuers"][code] = record
            if events is not None:
                result["checked"].append(code)
                result["unknown"].remove(code)
                result["events"].extend(events)
    now = datetime.now(CN)
    result["observed_at"] = now.isoformat()
    if now >= cutoff:
        return dict(result, checked=[], events=[], unknown=list(names), reason="采集超过截点")
    try:
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (cache / now.strftime("%Y-%m-%dT%H%M%S.%f.json")).open("x", encoding="utf-8") as f:
            json.dump(dict(result=result, proof=proof), f, ensure_ascii=False, indent=2)
    except OSError:
        return dict(result, checked=[], events=[], unknown=list(names), reason="存证失败")
    return result
