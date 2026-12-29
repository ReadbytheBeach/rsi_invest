"""Fetch only the pilot's public market observations. Keep source files local."""

import argparse
import datetime as dt
import errno
import hashlib
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import socket
import time
from urllib.error import URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

CN = ZoneInfo("Asia/Shanghai")
STOCKS = ("002371.SZ", "688981.SS", "688126.SS", "002475.SZ",
          "300024.SZ", "002230.SZ", "600362.SS", "601088.SS", "688202.SS")
START = dt.date(2020, 8, 1)
END = dt.date(2025, 12, 31)


def transport_error(exc):
    """只重试短时网络故障。HTTP 拒绝、文件错误和校验失败不重试。"""
    cause = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(cause, (ConnectionError, TimeoutError, IncompleteRead)):
        return type(cause).__name__
    if isinstance(cause, socket.gaierror) and cause.errno == socket.EAI_AGAIN:
        return "TemporaryNetworkError"
    if isinstance(exc, URLError) and getattr(cause, "errno", None) in (errno.ENETUNREACH, errno.EHOSTUNREACH):
        return "TemporaryNetworkError"
    return ""


def atomic(path, body):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_bytes(body)
    os.replace(temp, path)


def download(code, start, end):
    us = code == "^SOX"
    tz = ZoneInfo("America/New_York") if us else CN

    def midnight(day):
        return int(dt.datetime.combine(day, dt.time(), tz).timestamp())

    query = urlencode(dict(period1=midnight(start), period2=midnight(end + dt.timedelta(days=1)),
                           interval="1d", events="div,splits"))
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(code)}?{query}"
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as stream:
                raw = stream.read()
            result, = json.loads(raw)["chart"]["result"]
            meta = result["meta"]
            if meta["symbol"] != code or meta["currency"] != ("USD" if us else "CNY"):
                raise ValueError(f"Unexpected instrument {code}")
            dates = [dt.datetime.fromtimestamp(t, tz).date() for t in result["timestamp"]]
            if sorted(set(dates)) != dates or dates[0] < start or dates[-1] > end:
                raise ValueError(f"Invalid session dates {code}")
            details = dict(symbol=code, url=url, first=str(dates[0]), last=str(dates[-1]),
                           rows=len(dates), sha256=hashlib.sha256(raw).hexdigest())
            return raw, details
        except (OSError, ValueError, KeyError, TypeError):
            if attempt == 2:
                raise
            time.sleep(2 ** (attempt + 1))


def fetch(folder, end=END, benchmark=True):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    manifest = {}
    for code in STOCKS + (("^SOX",) if benchmark else ()):
        body, info = download(code, START, end)
        name = code.lstrip("^") + ".json"
        atomic(folder / name, body)
        manifest[name] = info
        print(code, info["first"], info["last"], info["rows"], flush=True)
        time.sleep(0.4)
    atomic(folder / "sources.json", (json.dumps(manifest, indent=2) + "\n").encode())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True, type=Path)
    fetch(parser.parse_args().data_dir)
