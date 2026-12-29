"""沪港通南向人民币纸面账户。只读取市场数据，不含任何交易接口。"""

from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
import errno
from hashlib import sha256
from http.client import HTTPException, IncompleteRead
import json
import math
from pathlib import Path
import socket
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import numpy as np

from fetch import atomic
from run import fit, predict


HK = ZoneInfo("Asia/Hong_Kong")
QUOTE_BASE = "https://push2.eastmoney.com/api/qt/stock/"
CNY_PER_HKD = 0.85483
START_HKD = round(35000 / CNY_PER_HKD, 2)
FIRST = date(2026, 12, 28)
LAST = date(2027, 2, 26)
NAMES = {"0700.HK": "腾讯控股", "1810.HK": "小米集团"}
LOTS = {"0700.HK": 100, "1810.HK": 200}
HOLIDAYS = {
    2026: "0101 0217 0218 0219 0403 0406 0407 0501 0525 0619 0701 1001 1019 1225".split(),
    2027: "0101 0208 0209 0326 0329 0405 0513 0609 0701 0916 1001 1008 1227".split(),
}


def session(day, delta=0):
    direction = 1 if delta > 0 else -1
    day += timedelta(days=delta)
    while day.year in HOLIDAYS:
        if day.weekday() < 5 and day.strftime("%m%d") not in HOLIDAYS[day.year]:
            return day
        day += timedelta(days=direction)
    raise ValueError("需更新港交所休市日历")


def read_public(path, url):
    if path.exists():
        return path.read_bytes()
    timeout = 4 if url.startswith(QUOTE_BASE) else 10
    with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=timeout) as f:
        raw = f.read()
    return raw


def history(code, end, cache):
    path = cache / f"{code}-{end}.json"
    begin = datetime(2021, 1, 1, tzinfo=HK)
    stop = datetime.combine(end + timedelta(days=1), datetime.min.time(), HK)
    query = urlencode(dict(period1=int(begin.timestamp()), period2=int(stop.timestamp()),
                           interval="1d", events="div,splits"))
    raw = read_public(path, f"https://query1.finance.yahoo.com/v8/finance/chart/{code}?{query}")
    row, = json.loads(raw)["chart"]["result"]
    meta = row["meta"]
    if (meta["symbol"], meta["currency"], meta["instrumentType"], meta["dataGranularity"],
            meta["exchangeTimezoneName"]) != (code, "HKD", "EQUITY", "1d", "Asia/Hong_Kong"):
        raise ValueError("港币证券校验失败")
    dates = [datetime.fromtimestamp(t, HK).date() for t in row["timestamp"]]
    if dates != sorted(set(dates)) or dates[-1] > end or any(d.weekday() >= 5 for d in dates):
        raise ValueError("港股日线日期异常")
    q, = row["indicators"]["quote"]
    bars = {}
    for day, op, cl, vol in zip(dates, q["open"], q["close"], q["volume"], strict=True):
        if all(x and math.isfinite(x) and x > 0 for x in (op, cl, vol)):
            bars[day] = (round(op, 3), round(cl, 3))
    if dates[-1] == end and not path.exists():
        atomic(path, raw)
    audit = {"yahoo": sha256(raw).hexdigest()}
    actions = {}
    for kind, entries in (row.get("events") or {}).items():
        for event in entries.values():
            ex = datetime.fromtimestamp(event["date"], HK).date()
            actions.setdefault(str(ex), []).append(kind)
    if actions:
        audit["actions"] = actions
    # 部分半日市行情缺成交量。只用同一股票同一交易日的有效报价补足。
    sym = "hk0" + code[:4]
    for d in [d for d in dates[-10:] if d not in bars]:
        extra = cache / f"{code}-{d}.quote"
        if d != end and not extra.exists():
            continue
        quote = read_public(extra, f"https://qt.gtimg.cn/q={sym}")
        data = quote.decode("gb18030", "replace").split("~")
        if not data[0].startswith("v_" + sym + "=") or data[2] != sym[2:]:
            raise ValueError("备用报价代码错误")
        if data[30][:10] == d.strftime("%Y/%m/%d") and float(data[6]) > 0:
            op, cl = float(data[5]), round(q["close"][dates.index(d)], 3)
            if (0 < float(data[34]) <= min(op, cl) <= max(op, cl) <= float(data[33])
                    and abs(float(data[4]) - q["close"][dates.index(d)-1]) < 0.001):
                bars[d] = (op, cl)
                audit[str(d)] = sha256(quote).hexdigest()
                if not extra.exists():
                    atomic(extra, quote)
    return bars, audit


def forecast(bars, end):
    # 两股最近三个交易日的日内收益，下一交易日的阳线为标签。
    dates = sorted(set.union(*(set(b) for b in bars.values())))
    returns = np.array([[b[d][1] / b[d][0] - 1 if d in b else np.nan
                         for b in bars.values()] for d in dates])
    x = np.hstack([returns[:-2], returns[1:-1], returns[2:]])
    if dates[-1] != end or dates[-3:-1] != [session(session(end, -1), -1), session(end, -1)]:
        raise ValueError("港股最新窗口不完整")
    complete = np.isfinite(x).all(axis=1)
    train = (complete[:-1] & np.isfinite(returns[3:]).all(axis=1)
             & np.array([d.year <= 2025 for d in dates[3:]]))
    if train.sum() < 500 or not complete[-1]:
        raise ValueError("港股建模样本不足")
    scores = {}
    for i, code in enumerate(bars):
        model = fit(x[:-1][train], (returns[3:, i][train] > 0).astype(float))
        scores[code] = round(float(predict(model, x[-1])), 8)
    return scores, int(train.sum())


LAST_ENTRY = date(2027, 2, 24)
HALF = date(2026, 12, 31)
START_CNY = 35000.0
STAGES = ("pre", "open", "preclose", "close")


def south(d):
    return (session(d) == d and not date(2027, 2, 5) <= d <= date(2027, 2, 14))


def next_day(d, settlement=False):
    while True:
        d += timedelta(days=1)
        if south(d) and (not settlement or d not in (date(2026, 12, 24), HALF)):
            return d


def due(d):
    return str(next_day(next_day(d, True), True))


def _round(n, mode=ROUND_HALF_UP):
    return float(Decimal(str(n)).quantize(Decimal("0.01"), rounding=mode))


def _positive(n):
    return isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n) and n > 0


def _price(n, up=False):
    for cap, tick in ((.25, .001), (10, .005), (20, .01), (50, .02), (100, .05),
                      (200, .1), (500, .2), (1000, .5), (2000, 1), (5000, 2), (9995, 5)):
        if 0.01 <= n <= cap:
            ticks = Decimal(str(n)) / Decimal(str(tick))
            return float(ticks.to_integral_value(ROUND_CEILING if up else ROUND_FLOOR) * Decimal(str(tick)))
    raise ValueError("超出股票报价范围")


def costs(gross):
    # 联交所普通港币股票单边收费，佣金与滑点为独立模拟假设。
    amount = Decimal(str(gross))
    fees = {"stamp": math.ceil(amount * Decimal("0.001"))}
    for k, r in (("sfc", "0.000027"), ("afrc", "0.0000015"), ("exchange", "0.0000565"),
                 ("settlement", "0.000042"), ("commission", "0.0003"), ("slippage", "0.0005")):
        fees[k] = _round(amount * Decimal(r))
    fees["commission"] = max(5.0, fees["commission"])
    return fees


def _window(day, stage, clock):
    hour = "12" if day == HALF else "16"
    start, stop = {"pre": ("09:00", "09:15"), "open": ("09:22", "09:30"),
                   "preclose": (hour + ":01", hour + ":06"), "close": (hour + ":10", hour + ":20")}[stage]
    return start <= clock < stop


def _load_cn(day, cache):
    try:
        import hk_cn
        return hk_cn.load(day, cache)
    except Exception as exc:
        return {"day": day, "reasons": ["南向资料读取失败 " + type(exc).__name__]}


def _observation(symbol, d, stage, folder, received=None):
    """实时保存分笔证据。成交必须与同日行情时间戳、价格一致。"""
    code = "0" + symbol[:4]
    if stage == "preclose":
        # 授权 CAS 参考价可由本地数据源提供。禁用收盘价或最后一笔连续成交代替。
        ref = json.loads((folder / "reference.json").read_bytes())
        if (ref["day"] != str(d) or not ref["source"] or not _window(d, stage, ref["time"])
                or ref["time"] > datetime.now(HK).strftime("%H:%M:%S")):
            raise ValueError("无当时的收市竞价参考价")
        price = ref["reference"][code]
        return dict(ref=price, sell=_price(price * .99, True))
    base = QUOTE_BASE
    url = base + "get?secid=116." + code + "&fields=f43,f44,f45,f46,f47,f57,f58,f59,f60,f86,f124,f292,f169,f170,f116,f84"
    path = folder / f"{stage}-{code}.quote"
    raw = read_public(path, url)
    if received is not None:
        received.append("quote")
    if not path.exists():
        atomic(path, raw)
    q = json.loads(raw)["data"]
    stamp = datetime.fromtimestamp(q["f86"], HK)
    if q["f57"] != code or q["f59"] != 3 or stamp > datetime.now(HK):
        raise ValueError("行情证券不符")
    if stage == "pre":
        if stamp.date() != d and stamp.date() != session(d, -1):
            raise ValueError("参考价过期")
        ref = (q["f60"] if stamp.date() == d else q["f43"]) / 1000
        return dict(ref=ref, buy=_price(ref * 1.01), sell=_price(ref * .99, True))
    url = base + "details/get?secid=116." + code + "&fields1=f1,f2,f3,f4,f5&fields2=f51,f52,f53,f54,f55&pos=-6"
    path = folder / f"{stage}-{code}.ticks"
    ticks = read_public(path, url)
    if received is not None:
        received.append("ticks")
    if not path.exists():
        atomic(path, ticks)
    data = json.loads(ticks)["data"]
    if data["market"] != 116 or data["code"] != code or stamp.date() != d:
        raise ValueError("分笔证券或日期错误")
    t, price, qty, *_ = data["details"][-1].split(",")
    if t != stamp.strftime("%H:%M:%S") or float(price) != q["f43"] / 1000:
        raise ValueError("非当次集合竞价成交")
    if stage == "open" and q["f46"] != q["f43"]:
        raise ValueError("开盘成交未能确认")
    return dict(at=t, price=float(price), volume=int(qty))


def _alternate_pre(symbol, d, folder):
    """只核对申报参考价。不得用普通报价推断竞价分笔。"""
    previous = session(d, -1)
    root = folder.parent.parent
    path = root / f"{symbol}-{previous}.json"
    if not path.is_file():
        raise ValueError("缺前一交易日已存收盘依据")
    item, = json.loads(path.read_bytes())["chart"]["result"]
    meta = item["meta"]
    if (meta["symbol"] != symbol or meta["currency"] != "HKD"
            or datetime.fromtimestamp(item["timestamp"][-1], HK).date() != previous):
        raise ValueError("前一交易日资料不符")
    close = item["indicators"]["quote"][0]["close"][-1]
    ticker = "hk0" + symbol[:4]
    raw = read_public(folder/f"pre-{ticker}.alt", "https://qt.gtimg.cn/q=" + ticker)
    fields = raw.decode("gb18030", "replace").split("~")
    stamp = datetime.strptime(fields[30], "%Y/%m/%d %H:%M:%S").replace(tzinfo=HK)
    if (not fields[0].startswith("v_"+ticker+"=") or fields[2] != ticker[2:]
            or stamp > datetime.now(HK) or not _positive(close)):
        raise ValueError("盘前备用行情不符")
    if stamp.date() == previous and stamp.hour >= (12 if previous == HALF else 16):
        ref = float(fields[3])
    elif stamp.date() == d and stamp.hour == 9 and stamp.minute < 15:
        ref = float(fields[4])
    else:
        raise ValueError("盘前备用行情过期")
    if not _positive(ref) or ref != round(close,3):
        raise ValueError("备用参考价与前收存在冲突")
    atomic(folder/f"pre-{ticker}.alt", raw)
    return dict(ref=ref, buy=_price(ref * 1.01), sell=_price(ref * .99, True), source="cross_checked")


def _transport_error(exc):
    """只重试短时网络故障。HTTP 拒绝、文件错误和校验失败不重试。"""
    cause = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(cause, (ConnectionError, TimeoutError, IncompleteRead)):
        return type(cause).__name__
    if isinstance(cause, socket.gaierror) and cause.errno == socket.EAI_AGAIN:
        return "TemporaryNetworkError"
    if isinstance(exc, URLError) and getattr(cause, "errno", None) in (errno.ENETUNREACH, errno.EHOSTUNREACH):
        return "TemporaryNetworkError"
    return ""


def _retry_window(d):
    now = datetime.now(HK)
    return now.date() == d and "09:22" <= now.strftime("%H:%M") < "09:27"


def capture(cache: Path, day: str, stage: str):
    """在指定时段保存一次市场快照。仅限本地，不发送委托。"""
    now, d = datetime.now(HK), date.fromisoformat(day)
    if stage not in STAGES:
        raise ValueError("未知快照类型")
    if now.date() != d or not FIRST <= d <= LAST or not south(d) or not _window(d, stage, now.strftime("%H:%M:%S")):
        return {"skipped": True}
    folder = cache / "auctions" / day
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / (stage + ".json")
    if path.exists():
        return json.loads(path.read_bytes())
    snap = {"day": day, "stage": stage, "items": {}, "errors": []}
    if stage == "pre":
        snap["cn"] = _load_cn(day, cache)
    if stage == "open":
        snap["attempts"] = {code: 1 for code in NAMES}
        snap["received"] = {code: [] for code in NAMES}
    failures, retry = {}, []
    invalid = (OSError, HTTPException, ValueError, KeyError, TypeError, IndexError)
    for code in NAMES:
        try:
            snap["items"][code] = _observation(code, d, stage, folder, snap.get("received", {}).get(code))
        except invalid as exc:
            network = _transport_error(exc) if stage == "open" else ""
            failures[code] = network or type(exc).__name__
            if network:
                retry.append(code)
            if stage == "pre" and isinstance(exc, (OSError, HTTPException)):
                try:
                    snap["items"][code] = _alternate_pre(code, d, folder)
                except invalid:
                    pass
    if retry and _retry_window(d):
        time.sleep(2)
        # 首次请求可能只留下报价。第二次独立取两份原件，禁止跨次拼接。
        second = folder / "open-retry"
        for code in retry:
            if not _retry_window(d):
                break
            try:
                second.mkdir(mode=0o700, exist_ok=True)
                snap["attempts"][code] = 2
                # 只记录最后一轮的响应，返回内容仍须独立通过核验。
                snap["received"][code] = []
                snap["items"][code] = _observation(code, d, stage, second, snap["received"][code])
                del failures[code]
            except invalid as exc:
                failures[code] = _transport_error(exc) or type(exc).__name__
    snap["errors"] = [code + " " + name for code, name in failures.items()]
    now = datetime.now(HK)
    snap["time"] = now.strftime("%H:%M:%S")
    if now.date() != d or not _window(d, stage, snap["time"]):
        return {"skipped": True}
    atomic(path, json.dumps(snap, ensure_ascii=False, allow_nan=False).encode())
    return snap


def _evidence(cache, d):
    data = {}
    for stage in STAGES:
        path = cache / "auctions" / str(d) / (stage + ".json")
        if path.exists():
            item = json.loads(path.read_bytes())
            if item["day"] == str(d) and item["stage"] == stage and _window(d, stage, item["time"]):
                data[stage] = item
    return data


def _fill(snap, d, code, side, opening):
    before, after = ("pre", "open") if opening else ("preclose", "close")
    order = snap.get(before, {}).get("items", {}).get(code, {})
    tick = snap.get(after, {}).get("items", {}).get(code, {})
    ref, limit, price = order.get("ref"), order.get(side), tick.get("price")
    hour = "12" if d == HALF else "16"
    lo, hi = ("09:20:00", "09:22:00") if opening else (hour + ":08:00", hour + ":10:00")
    if not all(_positive(v) for v in (ref, limit, price, tick.get("volume"))):
        return None
    if not lo <= tick.get("at", "") <= hi or tick["volume"] < LOTS[code]:
        return None
    band = Decimal("0.15" if opening else "0.05")
    if any(_price(p) != p or abs(Decimal(str(p)) - Decimal(str(ref))) > Decimal(str(ref)) * band
           for p in (price, limit)):
        return None
    # 同价时无法证明排队顺序。只接受限价严格优于撮合价的样本。
    if (side == "buy" and price >= limit) or (side == "sell" and price <= limit):
        return None
    return price


def initial():
    return dict(day=None, currency="CNY", cash=START_CNY, equity=START_CNY, available=START_CNY,
                fees=0.0, count=0, trade_count=0, trade=None, trades=[], notes=[], unverified=False,
                unsettled=[], position=None, next=None, target=None, scores={})


def _prior(old):
    if not old:
        return initial()
    if old.get("currency") == "CNY":
        return old
    if (old.get("day") == "2026-12-24" and old.get("cash") == START_HKD
            and old.get("count") == 0 and not old.get("fees") and not old.get("trade")
            and not old.get("position") and not old.get("unsettled")):
        s = initial()
        s.update({k: old[k] for k in ("day", "next", "target", "scores", "samples", "sources") if k in old})
        return s
    raise ValueError("港股账户币种或期初资金不符，不允许自动换算")


def _entry_gate(code, d, data, snap, cash):
    pre = snap.get("pre", {})
    cn = pre.get("cn", {})
    symbol = "0" + code[:4]
    if cn.get("day") != str(d) or cn.get("trading_day") is not True:
        return "缺当日上午南向交易服务确认"
    if symbol not in (cn.get("eligible") or []) or symbol not in (data.get("eligible") or []):
        return "未确认沪港通买入名单"
    if not all(_positive(cn.get(k)) for k in ("ref_sell", "ref_buy")):
        return "缺开市前参考汇率"
    stamp = cn.get("quota_time") or ""
    if not (f"{d} 09:00:00" <= stamp <= f"{d} " + pre["time"]) or not _positive(cn.get("quota")):
        return "开市前额度时点或余额未确认"
    limit = pre.get("items", {}).get(code, {}).get("buy")
    if not _positive(limit):
        return "缺竞价买入限价"
    gross = _round(limit * LOTS[code])
    frozen = _round((gross + sum(costs(gross).values())) * cn["ref_sell"], ROUND_CEILING)
    if not _positive(data.get("quota")) or frozen > min(cn["quota"], data["quota"]):
        return "未确认足够的买入额度"
    if frozen > cash:
        return "一手连费用超出可用现金"
    return None


def _book(s, d, code, side, price, rate, when):
    gross = _round(price * LOTS[code])
    detail = costs(gross)
    fee = _round(sum(detail.values()) * rate)
    gross_cny = _round(gross * rate)
    if side == "buy":
        basis = _round(gross_cny + fee)
        if basis > s["cash"]:
            s["notes"].append("结算成本超过现金，不融资")
            return
        s["position"] = dict(code=code, qty=LOTS[code], basis=basis, day=str(d), mark=basis,
                             price=price)
        s["cash"] = _round(s["cash"] - basis)
        amount = recognized = 0.0
    else:
        amount = _round(gross_cny - fee)
        recognized = min(amount, s["position"]["basis"])
        s["position"] = None
        s["count"] += 1
    s["unsettled"].append(dict(side=side, code=code, due=due(d), amount=amount, recognized=recognized))
    s["trade"] = dict(day=str(d), code=code, side=side, qty=LOTS[code], price_hkd=price,
                      fx=rate, gross_cny=gross_cny, costs_hkd=detail, fees=fee, auction=when, due=due(d))
    s["trades"].append(s["trade"])
    s["trade_count"] += 1
    s["fees"] = _round(s["fees"] + fee)


def _execute(s, d, target, data, snap):
    if not s["position"] and not target:
        return
    notes = s["notes"]
    if (data.get("day") != str(d) or data.get("trading_day") is not True
            or data.get("closed") in ("上午", "全天")
            or (data.get("closed") == "下午" and d != HALF)):
        notes.append("南向通道当日服务未核验")
        return
    if not all(_positive(data.get(k)) for k in ("settle_sell", "settle_buy")):
        notes.append("缺当日结算汇兑比率，不补记成交")
        return
    held = s["position"]
    code = held["code"] if held else target
    if not held:
        why = _entry_gate(code, d, data, snap, s["cash"])
        price = _fill(snap, d, code, "buy", True) if not why else None
        if price is None:
            notes.append(why or "缺有效开市竞价成交证据或限价未优于撮合价")
            return
        _book(s, d, code, "buy", price, data["settle_sell"], "open")
    if not s["position"]:
        return
    if (not _positive(data.get("ref_buy"))
            or "0" + code[:4] not in (data.get("eligible_sell") or [])
            or "0" + code[:4] not in (snap.get("pre", {}).get("cn", {}).get("eligible_sell") or [])):
        notes.append("可卖名单或参考汇率未确认，继续持有")
        return
    for opening in ([True, False] if held else [False]):
        price = _fill(snap, d, code, "sell", opening)
        if price is not None:
            _book(s, d, code, "sell", price, data["settle_buy"], "open" if opening else "close")
            return
    notes.append("卖出缺有效竞价参考价或成交证据，继续持有，下次先卖")


def _check_holding(pos, d, bars, audit, snap):
    """公司行动可能改变股数或价格单位，不能直接按原手数平仓。"""
    code = pos["code"]
    if pos.get("review"):
        return pos["review"]
    if pos["qty"] != LOTS[code]:
        return "持仓与一手数量不一致"
    if any(pos["day"] < day <= str(d) for day in audit.get(code, {}).get("actions", {})):
        return "持有期间出现分红、拆合或其他公司行动"
    prior = bars.get(code, {}).get(session(d, -1))
    close = pos.get("last_close")
    ref = snap.get("pre", {}).get("items", {}).get(code, {}).get("ref")
    if prior and close and abs(prior[1] - close) > 0.001:
        return "历史前收与封存估值不一致"
    expected = prior[1] if prior else close
    if ref and expected and abs(expected - ref) > 0.001:
        return "竞价参考价与前收不一致"
    if ref and pos.get("price") and not .7 <= ref / pos["price"] <= 1.3:
        return "参考价相对持仓成本波动超过风险检查范围"
    return None


def simulate(previous, current, bars, audit, snap, data):
    """人民币现金仅含可用金额。卖款交收前暂不确认正收益。"""
    old = _prior(previous)
    if old.get("report_day", "") > str(current):
        raise ValueError("港股报告日期逆序")
    if old.get("report_day") == str(current):
        return old
    s = dict(old, report_day=str(current), trade=None, trades=[], notes=[], unsettled=list(old["unsettled"]))
    trading = FIRST <= current <= LAST and south(current)
    if trading:
        s["day"] = str(current)
    if old["position"]:
        s["position"] = old["position"].copy()
        if current == session(current):
            s["position"]["review"] = _check_holding(s["position"], current, bars, audit, snap)
    if s["position"] and s["position"].get("review"):
        s["notes"].append(s["position"]["review"] + "，封存股数与估值，待人工核验")
    elif trading and s["position"] and not audit.get(s["position"]["code"], {}).get("yahoo"):
        s["notes"].append("缺公司行动核验资料，保留持仓")
    elif trading:
        target = old.get("target") if current <= LAST_ENTRY and old.get("next") == str(current) else None
        _execute(s, current, target, data, snap)
    elif current >= FIRST:
        s["notes"].append("南向休市或本期已结束")
    # 交收日收盘后才把卖款解冻，开盘下单不能提前花用。
    released = [u for u in s["unsettled"] if u["due"] <= str(current)]
    s["cash"] = _round(s["cash"] + sum(u["amount"] for u in released))
    s["unsettled"] = [u for u in s["unsettled"] if u["due"] > str(current)]
    for item in released:
        s["custody"] = item["code"] if item["side"] == "buy" else None
    # 组合费按自然日计提。卖出未交收的股份仍在登记持仓中。
    if s.get("custody"):
        symbol = s["custody"]
        mark = bars.get(symbol, {}).get(session(current))
        if mark and _positive(data.get("ref_buy")):
            s["custody_value"] = _round(mark[1] * LOTS[symbol] * data["ref_buy"])
        portfolio = _round(s.get("custody_value", START_CNY) * 0.00008 / 365)
        s["cash"] = _round(s["cash"] - portfolio)
        s["fees"] = _round(s["fees"] + portfolio)
        s["notes"].append(f"日终持股组合费估算 {portfolio:.2f} 元")
    else:
        s.pop("custody_value", None)
    position = s["position"]
    if position:
        pos = s["position"] = position.copy()
        end = session(current)
        code = pos["code"]
        if (not pos.get("review") and end in bars.get(code, {}) and str(end) not in audit.get(code, {})):
            close = bars[code][end][1]
            if not .7 <= close / pos["price"] <= 1.3:
                pos["review"] = "日终股价异常"
                s["notes"].append("日终股价异常，待核验")
            else:
                pos["last_close"] = close
                if _positive(data.get("ref_buy")) and data.get("day") == str(current):
                    pos["mark"] = _round(close * pos["qty"] * data["ref_buy"])
                else:
                    s["notes"].append("估值汇率未核，沿用上次估值")
        else:
            s["notes"].append("估值待核，沿用上次估值或成本")
    s["available"] = s["cash"]
    s["equity"] = _round(s["cash"] + (s["position"] or {}).get("mark", 0)
                         + sum(u["recognized"] for u in s["unsettled"]))
    s["unverified"] = bool(s["position"] or s["unsettled"] or (not trading and old.get("unverified")) or
                           any("缺" in n or "未确认" in n or "未核验" in n for n in s["notes"]))
    return s


def update(day: str, cache: Path, previous: dict | None) -> dict:
    now, current = datetime.now(HK), date.fromisoformat(day)
    if current > now.date() or (current == now.date() and now.hour < 17):
        raise ValueError("仅在港股盘后计算")
    end = session(min(current, LAST))
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    bars, audit = {}, {}
    for code in NAMES:
        try:
            bars[code], audit[code] = history(code, end, cache)
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            bars[code], audit[code] = {}, {}
    trading = FIRST <= current <= LAST and south(current)
    data = _load_cn(day, cache) if trading else {}
    snap = _evidence(cache, current) if trading else {}
    allowed = snap
    if day >= "2026-12-29" and trading:
        import intraday
        import intraday_hk
        allowed = intraday_hk.restrict(snap, intraday.read(cache.parent.parent, day, "hk"))
    s = simulate(previous, current, bars, audit, allowed, data)
    s["evidence"] = {stage: sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()
                     for stage, item in snap.items()}
    if not s["day"]:
        s["day"] = str(end)
    s.update(sources=audit, target=None, next=None, scores={}, samples=0)
    nxt = next_day(current)
    if FIRST <= nxt <= LAST_ENTRY:
        try:
            scores, n = forecast(bars, end)
            winner = max(scores, key=scores.get)
            s.update(scores=scores, samples=n, next=str(nxt))
            if not s["position"] and scores[winner] > .50 and nxt == session(end, 1):
                s["target"] = winner
        except (ValueError, IndexError, RuntimeError):
            s["notes"].append("行情不足，不生成新买入预案")
    if trading:
        s["notes"] += [note for note in data.get("reasons", []) if note not in s["notes"]]
    lines = ["### 沪港通南向 · 人民币模拟账户", "",
             f"港股日线截至 {end}。交易与交收按南向日历执行。", "",
             "| 公司 | 收盘（港元） | 当日 | 周至今 | 下个港股交易日日内上涨概率 |",
             "|---|---:|---:|---:|---:|"]
    monday = current - timedelta(days=current.weekday())
    base = session(monday - timedelta(days=1)) if end >= monday else None
    for code, name in NAMES.items():
        b = bars[code]
        if end not in b:
            lines.append(f"| {name} {code} | 待核 | — | — | — |")
            continue
        close = b[end][1]

        def change(d):
            return f"{close / b[d][1] - 1:+.2%}" if d in b else "缺数据"

        weekly = change(base) if base else ""
        score = f"{s['scores'][code]:.2%}" if s["scores"] else "—"
        lines.append(f"| {name} {code} | {close:.2f} | {change(session(end, -1))} | {weekly} | {score} |")
    lines += [""]
    for t in s["trades"]:
        side = "买入" if t["side"] == "buy" else "卖出"
        lines.append(f"- 模拟{side} {t['code']} {t['qty']} 股，单价 {t['price_hkd']:.3f} 港元，"
                     f"汇兑比率 {t['fx']:.5f}，折合费用 {t['fees']:.2f} 元，交收日 {t['due']}。")
    if not s["trades"]:
        lines.append("今日无模拟成交。")
    pos = s["position"]
    holding = f"持有 {pos['code']} {pos['qty']} 股，估值 {pos['mark']:,.2f} 元" if pos else "空仓"
    plan = "优先退出已有持仓" if pos else "无新买入预案"
    if s["target"]:
        plan = f"{s['next']} 候选 {NAMES[s['target']]} 一手，须先核验通道、额度和撮合证据"
    if current >= LAST:
        plan = "本期不再交易"
    lines += ["", f"{holding}。权益 {s['equity']:,.2f} 元，可用 {s['available']:,.2f} 元，"
              f"累计费用 {s['fees']:,.2f} 元，待交收 {len(s['unsettled'])} 笔。{plan}。"]
    if s["notes"]:
        lines += ["", "。".join(dict.fromkeys(s["notes"])) + "。"]
    if any(str(end) in a for a in audit.values()):
        lines += ["", "雅虎日线缺量，以腾讯开盘价和成交量交叉核对，收盘仅供估算。"]
    lines += ["", "本金 35,000 元。印花税、交易费、两项征费、交收费分别计算，另估佣金与滑点。"
              "仅用有分笔证据的竞价限价盘模拟，卖款交收前不确认正收益。模型概率未扣成本。"]
    return {"state": s, "markdown": "\n".join(lines) + "\n", "instruction": plan}
