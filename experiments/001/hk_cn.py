"""沪港通南向公开观测。09:10 记录开市前时段状态，盘后只使用当日早间凭据。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time
import hashlib
from http.client import HTTPException
import json
import math
from pathlib import Path
import re
import time as timer
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from fetch import transport_error

CN = ZoneInfo("Asia/Shanghai")
CODES = {"00700": "腾讯控股", "01810": "小米集团"}
BASE = "https://www.sse.com.cn/services/hkexsc/"
QUERY = "https://query.sse.com.cn/"
QUOTA = "https://yunhq.sse.com.cn:32042//v1/hkp/status/amount_status"
CALENDAR = BASE + "home/arrange/data_1135.js"
PAGE = {"isPagination": "true", "pageHelp.pageSize": 10, "pageHelp.pageNo": 1,
        "pageHelp.beginPage": 1, "pageHelp.cacheSize": 1, "pageHelp.endPage": 1}


def requests(day):
    yield "calendar", CALENDAR, "home/arrange/"
    yield "status", QUOTA, "home/"
    for code in CODES:
        query = urlencode(dict(PAGE, sqlId="COMMON_SSE_JYFW_HGT_XXPL_BDZQQD_L", keyword=code))
        yield code, QUERY + "commonQuery.do?" + query, "disclo/eligible/"
    stamp = day.replace("-", "")
    for name, sql in (("ref", "FW_HGT_GGTHL"), ("settle", "FW_HGT_JSHDBL")):
        query = urlencode(dict(PAGE, sqlId=sql, updateDate=stamp, updateDateEnd=stamp))
        yield name, QUERY + "commonSoaQuery.do?" + query, "disclo/ratios/"


def fetch(item):
    name, url, ref = item
    meta = {"url": url}
    try:
        def download():
            with urlopen(Request(url, headers={"Referer": BASE + ref}), timeout=6) as response:
                return response.read(1_000_000)

        try:
            raw = download()
        except (OSError, HTTPException) as exc:
            # 盘前只重取故障接口。结算汇率留待盘后，额度时效仍由 market 核验。
            failed = datetime.now(CN)
            if name == "settle" or not transport_error(exc) or failed.strftime("%H%M") != "0910":
                raise
            timer.sleep(1)
            if datetime.now(CN).replace(second=0, microsecond=0) != failed.replace(second=0, microsecond=0):
                raise
            meta["attempts"] = 2
            raw = download()
        meta["sha256"] = hashlib.sha256(raw).hexdigest()
        data = raw.decode("utf-8") if name == "calendar" else json.loads(raw)
        if name not in ("calendar", "status"):
            data = data["result"]
        return name, data, meta, raw
    except (OSError, HTTPException, TypeError, ValueError, KeyError) as exc:
        return name, None, dict(meta, error=type(exc).__name__), None


def calendar(raw, day):
    # 官方日历逐条列出不提供服务的时段，包括周末和半日市。不执行网页脚本。
    if not isinstance(raw, str):
        return None
    rows = re.findall(r"\[\s*'(\d{4}-\d\d-\d\d)'\s*,\s*'(全天|上午|下午)'", raw)
    if not rows or not min(rows)[0] <= day <= max(rows)[0]:
        return None
    if set(re.findall(r"'(\d{4}-\d\d-\d\d)'", raw)) != set(dict(rows)):
        return None
    return dict(rows).get(day, "正常")


def rates(rows, day):
    stamp = day.replace("-", "")
    matching = [r for r in rows or [] if r.get("currencyType") == "HKD"
                and r.get("validDate") == r.get("updateDate") == stamp]
    if len(matching) != 1:
        return None, None
    pair = tuple(float(matching[0][key]) for key in ("buyPrice", "sellPrice"))
    return pair if all(math.isfinite(p) and p > 0 for p in pair) else (None, None)


def market(data, now):
    # 上交所港股通专栏公开字段，三位依次为买入、卖出、当日交易开关。
    if not data or str(data["date"]) != now.strftime("%Y%m%d"):
        return None
    status = data["status"]
    stamp = str(int(status[0][1])).zfill(9)
    quote = datetime.strptime(str(data["date"]) + stamp, "%Y%m%d%H%M%S%f").replace(tzinfo=CN)
    flags = status[2][1].strip()
    if not re.fullmatch("[01]{3}", flags) or quote.time() < time(9) or not (
            0 <= (now - quote).total_seconds() <= 120):
        return None
    mode, cap, balance = str(status[5]), int(status[3]), int(status[4])
    if mode not in {"1", "2", "3"} or cap != 42_000_000_000:
        return None
    # 充足只披露下界。模式 2 以百万元为单位截尾，不能提高精度。
    quota = {"1": 0, "2": balance // 1_000_000 * 1_000_000, "3": cap * 3 // 10}[mode]
    if mode == "2" and not 0 <= balance < cap * 3 // 10:
        return None
    return dict(quota=quota if flags[0] == flags[2] == "1" else 0,
                quota_time=quote.strftime("%Y-%m-%d %H:%M:%S"),
                quota_is_floor=quota > 0, flags=flags)


def inspect(day, now, data):
    reasons, names = [], []
    closed = calendar(data.get("calendar"), day)
    trading = None if closed is None else closed != "全天" and date.fromisoformat(day).weekday() < 5
    if not trading or closed == "上午":
        reasons.append("交易日历缺失或当日上午不提供港股通服务")
    for code, name in CODES.items():
        rows = data.get(code)
        if (isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict)
                and rows[0].get("UPDATE_DATE") == day and rows[0].get("SECURITY_CODE") == code
                and rows[0].get("SECURITY_TYPE") == "股票" and rows[0].get("TRADE_FLAG") == "1"
                and str(rows[0].get("ABBR_CN")).startswith(name)):
            names.append(code)
        else:
            reasons.append(f"{code} 缺同日可交易名单证据")
    out = dict(day=day, captured=now.isoformat(), trading_day=trading, closed=closed,
               eligible=names, eligible_sell=[], quota=None, quota_time=None,
               quota_is_floor=False, reasons=reasons)
    for kind in ("ref", "settle"):
        try:
            buy, sell = rates(data.get(kind), day)
        except (AttributeError, KeyError, TypeError, ValueError):
            buy, sell = None, None
        out[kind + "_buy"], out[kind + "_sell"] = buy, sell
        if buy is None:
            reasons.append("缺当日参考汇率" if kind == "ref" else "缺当日结算汇兑比率")
    if now.date().isoformat() == day and time(9) <= now.time() < time(9, 15):
        try:
            status = market(data.get("status"), now)
        except (IndexError, AttributeError, ValueError, TypeError, KeyError, OverflowError):
            status = None
        if status and trading and closed != "上午" and status["flags"][2] == "1":
            out.update(status)
            if status["flags"][1] == "1":
                out["eligible_sell"] = names.copy()
            if status["flags"][0] != "1" or not status["quota"]:
                reasons.append("市场暂停买入或无可核验余额")
    return out


def merge_morning(out, am):
    """晚间保持实际开市前的申报依据，不能拿收市额度替代。"""
    day = out["day"]
    captured = datetime.fromisoformat(am["captured"]).astimezone(CN)
    if (captured.date().isoformat() != day or am["day"] != day
            or not time(9) <= captured.time() < time(9, 15)):
        return
    keys = ("eligible_sell", "quota", "quota_time", "quota_is_floor", "ref_buy", "ref_sell")
    frozen = {key: am[key] for key in keys}
    if am["trading_day"] is not True or out["trading_day"] is not True:
        return
    current = set(out["eligible"])
    frozen["eligible"] = [s for s in am["eligible"] if s in current]
    frozen["eligible_sell"] = [s for s in am["eligible_sell"] if s in current]
    frozen["morning_sources"] = am["sources"]
    frozen["reasons"] = list(dict.fromkeys(out["reasons"] + [s for s in am["reasons"] if "结算" not in s]))
    out.update(frozen)


def load(day: str, cache: Path) -> dict:
    if date.fromisoformat(day).isoformat() != day or day > datetime.now(CN).date().isoformat():
        raise ValueError("需传入非未来的 YYYY-MM-DD")
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(fetch, requests(day)))
    now = datetime.now(CN)
    folder = cache / "southbound" / day
    path = folder / now.strftime("%Y%m%dT%H%M%S.%f")
    out = inspect(day, now, {name: data for name, data, _, _ in rows})
    out["sources"] = {name: meta for name, _, meta, _ in rows}
    if now.date().isoformat() > day or now.time() >= time(9, 15):
        try:
            merge_morning(out, json.loads((folder / "morning.json").read_bytes()))
        except (OSError, KeyError, TypeError, ValueError):
            pass
    if out["quota"] is None:
        out["reasons"].append("缺当日 09:00 至 09:15 前有效额度快照，禁止买入")
    try:
        path.mkdir(parents=True, mode=0o700, exist_ok=False)
        for name, _, _, raw in rows:
            if raw:
                (path / (name + ".raw")).write_bytes(raw)
        receipt = path / "receipt.json"
        receipt.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        if day == now.date().isoformat() and time(9) <= now.time() < time(9, 15):
            pending = path / "morning.tmp"
            pending.write_bytes(receipt.read_bytes())
            pending.replace(folder / "morning.json")
    except OSError:
        out.update(quota=None, quota_time=None, eligible_sell=[])
        out["reasons"].append("观测存证失败，暂停模拟")
    return out


capture = load
