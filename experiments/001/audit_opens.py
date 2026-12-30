"""只读复核首三个交易日的沪深开盘快照，输出汇总，不下载或导出行情原件。"""

import argparse
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path

import auction
import book
import daily
import fetch
import intraday
import open_check

SESSIONS = ("2026-12-28", "2026-12-29", "2026-12-30")
PAPER = Path(__file__).resolve().parents[2] / "paper"


def audit(cache):
    # 每次只打开当期封存的日线。下一期的版本只单列统计，不能回填前一日评分。
    history = [json.loads((PAPER / f"{daily.ZERO}.json").read_bytes())]
    follow_up = {}
    results = []
    for day in SESSIONS:
        now = open_check._now()
        if day >= str(now.date()):
            raise ValueError("只允许检查已经结束的历史日期")
        folder = cache / "snapshots" / day
        manifest = json.loads((folder / "sources.json").read_bytes())
        for code in fetch.STOCKS:
            name = code + ".json"
            entry = manifest[name]
            if (
                entry["symbol"] != code
                or entry["last"] != day
                or entry["sha256"] != sha256((folder / name).read_bytes()).hexdigest()
            ):
                raise ValueError(f"{day} {code} 与本地采集清单不符")
        bars = book.records(folder)
        counts = Counter()
        for (earlier, code), price in follow_up.items():
            if bars[earlier][code]["open"] == price:
                counts["next_snapshot_agrees"] += 1
        counts["rechecked"] = len(follow_up)
        follow_up = {}
        cutoff = datetime.fromisoformat(day + "T09:29:59").replace(tzinfo=fetch.CN)
        pair = intraday.dual(cache, day, cutoff)
        quotes = auction.read(cache, day)
        published = json.loads((PAPER / f"{day}.json").read_bytes())
        for code in fetch.STOCKS:
            q = pair.get(code)
            sina = open_check._sina(cache, code, day, now)
            if not q or not sina or q["open"] != sina[0]:
                counts["missing_or_disputed"] += 1
                continue
            op, _, high, low = open_check._yahoo(folder, code, day)
            if round(op, 2) == q["open"]:
                counts["three_agree"] += 1
            else:
                counts["inside" if low <= op <= high else "outside"] += 1
                follow_up[day, code] = q["open"]
                if round(op, 2) == bars["2026-12-25"][code]["open"]:
                    counts["matches_dec25"] += 1
        for session in SESSIONS:
            if session > day:
                break
            for code, bar in bars[session].items():
                checked = open_check.verified_bar(
                    folder, code, session, bar, quotes.get(code) if day == session else None
                )
                bars[session][code] = checked
                if day == session:
                    checked["auction"] = quotes.get(code)
                    if checked.get("open_check") == open_check.SCORE_ONLY:
                        counts["score_only"] += 1
                    if checked["adj_open"] is None:
                        counts["pending"] += 1
        recalculated = daily.score(history, bars, day)
        if day >= intraday.START:
            for key in ("main", "own"):
                prior = intraday.gate(cache, day, key, history[-1][key])
                scores = published["signals" if key == "main" else "own_signals"]
                replay = daily.advance(prior, bars[day], day, scores)
                for field in ("trades", "cash", "position", "equity", "total_fees"):
                    if replay[field] != published[key][field]:
                        raise ValueError(f"{day} {key} {field} 复算与封存账本不同")
        results.append(
            dict(
                day=day,
                checked=len(fetch.STOCKS),
                counts=dict(counts),
                published=published["evaluation"],
                replay=recalculated,
            )
        )
        history.append(published)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path, help="本机保留的采集目录")
    print(json.dumps(audit(parser.parse_args().cache), ensure_ascii=False, indent=2))
