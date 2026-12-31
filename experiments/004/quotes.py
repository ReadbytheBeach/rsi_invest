"""实验 004 沪深收盘观察，只写调用方指定的私有缓存，不接触模拟盘。

按输入顺序每 50 只分别取腾讯和新浪。原始响应和含地址、核验截止时点、摘要的
同名清单仅供本机复算。复跑须使用相同名单、顺序和日期，不覆盖坏件或冲突。
调用方负责交易日历。这里只核验当日未复权开高低收，不使用昨收，不推断可成交性。
"""

from datetime import datetime, time
from decimal import Decimal
from hashlib import sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import unicodedata
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

CN = ZoneInfo("Asia/Shanghai")
BASE = {"qq": "https://qt.gtimg.cn/q=", "sina": "https://hq.sinajs.cn/list="}
BATCH, MAX_BYTES = 50, 512_000


def _symbols(codes):
    if len(codes) != len(set(codes)) or not all(
        re.fullmatch(r"(?:6[0-9]{5}\.SS|[03][0-9]{5}\.SZ)", s) for s in codes
    ):
        raise ValueError("只接受不重复的沪深 A 股代码")
    return {("sh" if s.endswith(".SS") else "sz") + s[:6]: s for s in codes}


def _local(now):
    if now.tzinfo is None:
        raise ValueError("采集时点必须带时区")
    return now.astimezone(CN)


def _cents(value):
    if not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,8})?", value):
        raise ValueError("价格格式异常")
    n = Decimal(value) * 100
    if n != int(n):
        raise ValueError("价格精度小于一分")
    return int(n)


def decode_rows(source, raw, codes):
    """纯字段解码，可核对盘中样本；此处不做收盘验收，禁止直接用于统计。"""
    symbols = _symbols(codes)
    prefix, sep = {"qq": ("v_", "~"), "sina": ("var hq_str_", ",")}[source]
    rows, seen = {}, set()
    for line in raw.splitlines():
        try:
            text = line.decode("gb18030").strip()
            match = re.fullmatch(prefix + r'((?:sh|sz)[0-9]{6})="([^"]*)";', text)
            if not match or match[1] not in symbols:
                continue
            ticker, body = match.groups()
            code = symbols[ticker]
            if code in seen:
                rows.pop(code, None)
                continue
            seen.add(code)
            a = body.split(sep)
            if source == "qq":
                if a[2] != code[:6] or a[0] != ("1" if ticker.startswith("sh") else "51"):
                    continue
                if not re.fullmatch(r"[0-9]{14}", a[30]):
                    continue
                stamp = datetime.strptime(a[30], "%Y%m%d%H%M%S")
                name, volume, indices = a[1], a[6], (5, 33, 34, 3)
                status = a[40].strip()
            else:
                stamp = datetime.strptime(a[30] + " " + a[31], "%Y-%m-%d %H:%M:%S")
                if [str(stamp.date()), str(stamp.time())] != a[30:32]:
                    continue
                name, volume, indices, status = a[0], a[8], (1, 4, 5, 3), a[32]
            name = "".join(unicodedata.normalize("NFKC", name).upper().split())
            if not name or not name.isprintable() or not volume.isascii() or not volume.isdigit():
                continue
            rows[code] = dict(
                name=name,
                stamp=stamp.replace(tzinfo=CN),
                status=status,
                volume=int(volume),
                ohlc=[_cents(a[i]) for i in indices],
            )
        except (IndexError, ValueError, OverflowError):
            continue
    return rows


def _quality(row, source, cutoff):
    if (
        not row
        or row["stamp"].date() != cutoff.date()
        or not time(15) <= row["stamp"].time() <= cutoff.time()
    ):
        return "missing"
    # 两端成交量单位可能不同，只校验正量。特殊名称和非正常状态一律不纳入。
    if (
        not row["volume"]
        or row["status"] != ("" if source == "qq" else "00")
        or re.search(r"^(?:S?\*?ST|PT|XD|XR|DR)|退|停牌", row["name"])
    ):
        return "excluded"
    op, high, low, close = row["ohlc"]
    if not 0 < low <= min(op, close) <= max(op, close) <= high:
        return "missing"
    return "excluded" if low == high else "ok"


def _compare(codes, packets):
    data = {src: decode_rows(src, raw, codes) for src, (raw, _) in packets.items()}
    out = dict(bars={}, missing=[], conflicts=[], excluded=[])
    for code in codes:
        flags = {_quality(data[s].get(code), s, cutoff) for s, (_, cutoff) in packets.items()}
        if "excluded" in flags:
            out["excluded"].append(code)
        elif "missing" in flags:
            out["missing"].append(code)
        else:
            a, b = data["qq"][code], data["sina"][code]
            if a["name"] != b["name"] or a["ohlc"] != b["ohlc"]:
                out["conflicts"].append(code)
            else:
                out["bars"][code] = a["ohlc"]
    return out


def compare(codes, qq_raw, sina_raw, now):
    """纯双源核验。盘前、盘中或跨日期的报价不进 bars。"""
    cutoff = _local(now)
    return _compare(codes, {"qq": (qq_raw, cutoff), "sina": (sina_raw, cutoff)})


class Refused(Exception):
    """停止对当前来源发起后续批次请求。"""


def _packet(folder, source, index, codes, now):
    url = BASE[source] + ",".join(_symbols(codes))
    stem = f"{now.date()}-{source}-{index:03}"
    path, meta = folder / (stem + ".raw"), folder / (stem + ".json")
    if path.exists() or meta.exists():
        info = json.loads(meta.read_bytes())
        cutoff = _local(datetime.fromisoformat(info["asof"]))
        raw = path.read_bytes()
        if (
            info["url"] != url
            or cutoff.date() != now.date()
            or cutoff > now
            or info["sha256"] != sha256(raw).hexdigest()
        ):
            raise ValueError("缓存来源、截止时点或摘要不符")
        return raw, cutoff
    headers = {"User-Agent": "Mozilla/5.0"}
    if source == "sina":
        headers["Referer"] = "https://finance.sina.com.cn/"
    with urlopen(Request(url, headers=headers), timeout=4) as response:
        if response.geturl() != url:
            raise Refused
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES or not raw.lstrip().startswith(
        b"v_" if source == "qq" else b"var hq_str_"
    ):
        raise Refused
    info = dict(url=url, asof=now.isoformat(), sha256=sha256(raw).hexdigest())
    for target, payload in ((path, raw), (meta, json.dumps(info).encode())):
        with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(payload)
    return raw, now


def collect(folder: Path, codes: list[str], now: datetime) -> dict:
    """按北京时间截止点验收。拒绝访问即停用本轮该源，缺件或坏件不跨批拼接。"""
    now = _local(now)
    _symbols(codes)
    if now.time() < time(15):
        return dict(bars={}, missing=list(codes), conflicts=[], excluded=[])
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    result = dict(bars={}, missing=[], conflicts=[], excluded=[])
    stopped = set()
    for i in range(0, len(codes), BATCH):
        batch = codes[i : i + BATCH]
        packets = {source: (b"", now) for source in BASE}
        for source in BASE:
            if source in stopped:
                continue
            try:
                packets[source] = _packet(folder, source, i // BATCH, batch, now)
            except HTTPError as exc:
                if 400 <= exc.code < 500 or exc.code == 501:
                    stopped.add(source)
            except Refused:
                stopped.add(source)
            except (OSError, HTTPException, ValueError, TypeError, KeyError):
                continue
        parts = _compare(batch, packets)
        result["bars"].update(parts["bars"])
        for key in ("missing", "conflicts", "excluded"):
            result[key].extend(parts[key])
    return result
