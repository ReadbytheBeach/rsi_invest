"""Run time-bound quote checks separately from the end-of-day ledger."""
from datetime import datetime
from pathlib import Path
import os
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"experiments/001"))
import auction
import fetch
import hk

if __name__ == "__main__":
    now = datetime.now(fetch.CN)
    cache = Path(os.environ["PAPER_CACHE"])
    minute = now.strftime("%H%M")
    stage = {"0910":"pre", "0926":"open", "1202":"preclose", "1215":"close",
             "1602":"preclose", "1615":"close"}.get(minute)
    if "2026-12-28" <= str(now.date()) <= "2027-02-26" and now.weekday() < 5:
        if minute in {"0926","0928"}:
            try:
                auction.capture(cache, now)
            except Exception as exc:
                print("No mainland call observation", type(exc).__name__)
        if stage:
            hk.capture(cache/"observations"/"hk", str(now.date()), stage)
