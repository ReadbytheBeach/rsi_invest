"""Run time-bound quote checks separately from the end-of-day ledger."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import json
import os
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"experiments/001"))
import auction
import bj
import notices
import fetch
import hk

def mainland(cache, now):
    try:
        auction.capture(cache, now)
    except Exception as exc:
        print("No mainland call observation", type(exc).__name__)


def run(cache, now):
    minute = now.strftime("%H%M")
    stage = {"0910":"pre", "0926":"open", "1202":"preclose", "1215":"close",
             "1602":"preclose", "1615":"close"}.get(minute)
    if "2026-12-28" <= str(now.date()) <= "2027-02-26" and now.weekday() < 5:
        if minute == "1842" and bj._session(now.date()):
            dest = cache/"alerts"/f"{now.date()}.json"
            if not dest.exists():
                alerts = notices.observe(str(now.date()), cache/"observations"/"notices")
                dest.parent.mkdir(exist_ok=True, parents=True)
                fetch.atomic(dest, json.dumps(alerts, ensure_ascii=False).encode())
                print("Issuer checks", len(alerts["checked"]), "alerts", len(alerts["events"]))
        if minute == "0926":
            # 各自独立落盘，任何一侧等待网络时另一侧仍可及时取得证据。
            with ThreadPoolExecutor(max_workers=1) as pool:
                domestic = pool.submit(mainland, cache, now)
                hk.capture(cache/"observations"/"hk", str(now.date()), stage)
                domestic.result()
        elif minute == "0928":
            mainland(cache, now)
        elif stage:
            hk.capture(cache/"observations"/"hk", str(now.date()), stage)


if __name__ == "__main__":
    run(Path(os.environ["PAPER_CACHE"]), datetime.now(fetch.CN))
