"""Keep time-stamped opening evidence locally. Never retroactively accept a closing quote."""
from datetime import datetime
import json
import math
from pathlib import Path
from urllib.request import Request, urlopen

import bj
import fetch
import ledger

LIMITS = {**ledger.LIMITS, **bj.LIMITS}
TICKERS = {{"SS":"sh", "SZ":"sz", "BJ":"bj"}[s[-2:]] + s[:6]: s for s in LIMITS}
URL = "https://qt.gtimg.cn/q=" + ",".join(TICKERS)


def parse(raw, captured):
    evidence = {}
    if not "0925" <= captured.strftime("%H%M") < "0930":
        return evidence
    for line in raw.decode("gb18030", errors="replace").splitlines():
        symbol, _, data = line.partition('="')
        code = TICKERS.get(symbol.removeprefix("v_"))
        if not code:
            continue
        a = data.rstrip('";').split("~")
        try:
            stamp = datetime.strptime(a[30], "%Y%m%d%H%M%S").replace(tzinfo=fetch.CN)
            if (stamp.date() != captured.date() or stamp > captured
                    or not "0925" <= stamp.strftime("%H%M") < "0930"
                    or a[2] != code[:6] or any(tag in a[1].upper() for tag in ("ST","退","XD","XR","DR"))):
                continue
            price, prev, op, volume, hi, lo = (float(a[i]) for i in (3,4,5,6,47,48))
            if not all(math.isfinite(v) and v > 0 for v in (price,prev,op,volume,hi,lo)):
                continue
            if not (price == op and (lo,hi) == ledger.bands(prev,LIMITS[code]) and lo <= op <= hi):
                continue
            # Vendors may use lots rather than shares. Count each reported unit as at most one share.
            evidence[code] = dict(day=str(stamp.date()), timestamp=a[30], open=op, volume=int(volume),
                                  prev_close=prev, upper=hi, lower=lo)
        except (IndexError, TypeError, ValueError, OverflowError):
            continue
    return evidence


def capture(cache, now):
    if not bj._session(now.date()) or not "0925" <= now.strftime("%H%M") < "0930":
        return
    path = cache/"auction"/str(now.date())
    path.mkdir(parents=True, exist_ok=True)
    with urlopen(Request(URL, headers={"User-Agent":"Mozilla/5.0"}), timeout=9) as r:
        raw = r.read()
    captured = datetime.now(fetch.CN)
    if captured.date() == now.date() and captured.strftime("%H%M") < "0930":
        fetch.atomic(path/captured.strftime("%H%M%S.txt"),raw)
        print("Opening quotes checked", len(parse(raw, captured)))


def read(cache: Path, day):
    if not bj._session(datetime.fromisoformat(day).date()):
        return {}
    evidence, conflicts = {}, set()
    for f in sorted((cache/"auction"/day).glob("??????.txt")):
        captured = datetime.strptime(day+f.stem,"%Y-%m-%d%H%M%S").replace(tzinfo=fetch.CN)
        for s, q in parse(f.read_bytes(),captured).items():
            prior = evidence.setdefault(s,q)
            if any(prior[k] != q[k] for k in ("open","volume","prev_close","upper","lower")):
                conflicts.add(s)
    return {s:q for s,q in evidence.items() if s not in conflicts}
