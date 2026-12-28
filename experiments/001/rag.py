"""本机只读问答。先根据可见日和问题提取事实，再约束模型选取解释。"""
from contextlib import closing
from datetime import date, timedelta
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import unicodedata
import urllib.request

INDEX = "evidence.sqlite3"
LABELS = dict(forecast="历史方向", replay="历史回放", plan="预案", decision="决策",
              trade="本期成交", risk="风险记录", rule="策略规则", balance="账户汇总", quality="数据质量")
LOCAL = threading.BoundedSemaphore(1)


def tokens(text):
    """中文连续二字词。SQL 只使用参数化的词项。"""
    return sorted({s[i:i+2] for s in re.findall(r"[一-鿿]+", text) for i in range(len(s)-1)})


def build(path: Path, docs: list[dict], stocks: dict, asof: str):
    """限定快照截点，完整写入后一次切换。失败时保留上个完整版本。"""
    cutoff = date.fromisoformat(asof)
    if str(cutoff) != asof:
        raise ValueError("日期格式错误")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        with closing(sqlite3.connect(tmp)) as db, db:
            db.executescript("""
                CREATE TABLE config (asof TEXT, stocks TEXT);
                CREATE TABLE facts (id TEXT UNIQUE NOT NULL, kind TEXT, code TEXT, market TEXT,
                    day TEXT, available TEXT, prob REAL, doc TEXT);
                CREATE VIRTUAL TABLE words USING fts5(terms);
            """)
            db.execute("INSERT INTO config VALUES (?, ?)", (asof, json.dumps(stocks)))
            for d in docs:
                when = date.fromisoformat(d["available"])
                if when > cutoff:
                    continue
                p = d["prob"]
                if (str(when) != d["available"] or str(date.fromisoformat(d["day"])) != d["day"]
                        or d["day"] > d["available"] or d["kind"] not in LABELS
                        or d["code"] and d["code"] not in stocks
                        or p is not None and not 0 <= p <= 1 or not d["sources"]):
                    raise ValueError("证据无法核对")
                row = db.execute("INSERT INTO facts VALUES (?,?,?,?,?,?,?,?)",
                                 (d["id"], d["kind"], d["code"], d.get("market", "沪深"),
                                  d["day"], d["available"], p, json.dumps(d, ensure_ascii=False, allow_nan=False)))
                db.execute("INSERT INTO words(rowid,terms) VALUES (?,?)", (row.lastrowid, " ".join(tokens(d["text"]))))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _symbols(q, stocks):
    matched = {c for c, name in stocks.items() if name in q}
    for name, code in (("腾讯", "0700.HK"), ("小米", "1810.HK")):
        if name in q:
            matched.add(code)
    for digits, suffix in re.findall(r"(?<![\d.])(\d{4,6})(?:\.([A-Z]{2}))?(?![\d.%])", q.upper()):
        found = {c for c in stocks if (c.split(".")[0] == digits or
                 c.endswith(".HK") and digits == "0"+c[:4]) and
                 (not suffix or c.endswith("."+("SS" if suffix == "SH" else suffix)))}
        if not found:
            return None
        matched.update(found)
    return matched


def _find(db, q, stocks, cutoff):
    for word, offset in (("今天", 0), ("当日", 0), ("昨日", 1), ("昨天", 1), ("前天", 2)):
        if word in q:
            q = q.replace(word, str(date.fromisoformat(cutoff) - timedelta(days=offset))+" ")
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", q)
    q = re.sub(r"\d{4}-\d{2}-\d{2}", "", q)
    codes = _symbols(q, stocks)
    markets = [m for m, word in (("北交所", "北交"), ("港股通", "港股"), ("沪深", "沪深")) if word in q]
    probs = re.findall(r"(-?\d+(?:\.\d+)?)\s*%", q)
    if codes is None or len(codes) > 1 or max(map(len, (markets, dates, probs))) > 1:
        return [], None
    code = next(iter(codes), "")
    p = float(probs[0])/100 if probs else None
    replay = any(k in q for k in ("回放", "回测", "历史交易", "历史盈亏"))
    explicit = any(k in q for k in ("风险", "没买", "买", "卖", "成交", "预案", "计划", "开仓",
                                    "盈亏", "费用", "交收", "本期", "公告", "规则", "风控"))
    forecast = not replay and (any(k in q for k in ("相近", "相似", "方向", "历史预测"))
                               or p is not None and not explicit)
    balance = (not replay and not forecast and
               (any(k in q for k in ("累计", "组合", "账户", "总收益", "总盈亏", "总费用", "年化", "总计",
                                      "仓位", "资金", "占比", "浮盈", "权益", "净值"))
                or not code and any(k in q for k in ("盈亏", "收益")) and
                not any(k in q for k in ("成交", "卖出", "交易", "逐笔", "配对", "交收"))))
    if balance and (code or "年化" in q):
        return [], None
    where, args = ["available <= ?"], [cutoff]
    for field, value in (("code", code), ("market", next(iter(markets), ""))):
        if value:
            where.append(field + "=?")
            args.append(value)
    if dates:
        where.append("(day=? OR json_extract(doc,'$.sold_on')=?)")
        args.extend([dates[0], dates[0]])
    order = "available DESC, rowid DESC"
    terms = []
    if not code:
        # 没有已知标的时，保留查询里的专名，防止把别家公司的记录移给它。
        remaining = re.sub(r"港股通|港股|沪深|北交所|北交|本期|最新|股票|什么原因|为什么|没有买入|没买|未买|未成交|不买|成交|"
                           r"累计|组合|账户|资金|占比|权益|总收益|总费用|总盈亏|净值|仓位|浮盈|可用|总计|净盈亏|"
                           r"买入|卖出|风险|风控|规则|预案|计划|当日|今天|模拟|交易|记录|盈亏|费用|"
                           r"收益|情况|查询|查看|请问|如何|哪些|开仓|交收|有没有|怎么|没有|行情|报价|数据质量|缺口|断连|缺失", " ", q)
        terms = tokens(remaining)
        if terms:
            where.append("rowid IN (SELECT rowid FROM words WHERE words MATCH ?)")
            args.append(" AND ".join(terms))
    if balance:
        where.append("kind='balance'")
        if not markets:
            where.append("market='组合'")
    elif forecast or replay:
        if not code or (p is not None and not 0 <= p <= 1):
            return [], None
        where.append("kind=?")
        args.append("forecast" if forecast else "replay")
        if p is None and not dates:
            anchor = db.execute("""SELECT prob FROM facts WHERE code=? AND available<=?
                AND kind IN ('decision','plan','risk') AND prob IS NOT NULL
                ORDER BY available DESC, rowid DESC LIMIT 1""", (code, cutoff)).fetchone()
            if anchor:
                p = anchor[0]
        if p is None and forecast and not dates:
            return [], None
        if p is not None:
            where.append("abs(prob-?) <= 0.020000000001")
            args.append(p)
            order = "abs(prob-?), " + order
            args.append(p)
    else:
        # 交收确认后用带量价、理由和配对盈亏的记录取代同一卖出的待交收描述。
        where.append("""id NOT IN (SELECT 'paper:'||json_extract(doc,'$.sold_on')||':hk:sell'
                        FROM facts WHERE id LIKE '%:hk:settled:%' AND available<=?
                        AND json_extract(doc,'$.sold_on') IS NOT NULL)""")
        args.append(cutoff)
        if any(k in q for k in ("报价", "行情", "缺口", "数据质量", "断连")):
            where.append("kind='quality'")
        elif any(k in q for k in ("风险", "风控", "公告", "灾害", "不可抗力", "规则")):
            where.append("kind IN ('risk','rule')")
            order = "(kind='risk') DESC, " + order
        elif any(k in q for k in ("没买", "未买", "没有买", "不买", "未成交", "没成交", "计划", "预案", "开仓")):
            where.append("kind IN ('risk','plan','decision')")
            if any(k in q for k in ("没买", "未买", "没有买", "不买", "未成交", "没成交")):
                where.append("""(doc LIKE '%未成交。%' OR doc LIKE '%未超过%' OR doc LIKE '%未安排新买入%'
                             OR doc LIKE '%新开仓被否决%')""")
        elif any(k in q for k in ("成交", "买入", "卖出", "费用", "盈亏", "收益", "交收")):
            where.append("kind='trade'")
            if "卖出" in q and "买入" not in q:
                where.append("(id LIKE '%:sell' OR id LIKE '%:settled:%')")
            elif "买入" in q and "卖出" not in q:
                where.append("id LIKE '%:buy'")
            if "盈亏" in q or "收益" in q:
                where.append("json_extract(doc,'$.pnl') IS NOT NULL")
        else:
            where.append("kind IN ('plan','decision','risk','trade')")
            if not (code or markets or dates or terms):
                return [], None
    limit = 1 if balance else 3
    records = db.execute(f"SELECT doc FROM facts WHERE {' AND '.join(where)} ORDER BY {order} LIMIT {limit}", args)
    hits = [json.loads(r[0]) for r in records]
    # 先固定最近邻，再逐笔查找同日同股的完整回放。盈亏不参与选择。
    if forecast:
        for d in hits.copy():
            paired = db.execute("""SELECT doc FROM facts WHERE kind='replay' AND code=? AND day=?
                                   AND available<=? AND prob=?""", (code, d["day"], cutoff, d["prob"])).fetchone()
            if paired:
                hits.append(json.loads(paired[0]))
    return hits, p


def local_generate(prompt, options):
    """只允许已有本机模型从已核实的解释中选句，禁止出站代理和并发推理。"""
    if not LOCAL.acquire(blocking=False):
        return None
    try:
        schema = dict(type="object", required=["insight"],
                      properties=dict(insight=dict(type="string", enum=options)))
        payload = dict(model="qwen3:0.6b", stream=False, think=False, keep_alive="2m", format=schema,
                       prompt=prompt, options=dict(temperature=0, seed=42, num_predict=120, num_ctx=2048, num_thread=2))
        request = urllib.request.Request("http://127.0.0.1:11434/api/generate", json.dumps(payload).encode(),
                                         {"Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=12) as resp:
            reply = json.loads(resp.read(32768))
        return json.loads(reply["response"])["insight"]
    finally:
        LOCAL.release()


def _summary(hits, p, stocks):
    first = hits[0]
    if first["kind"] in ("forecast", "replay"):
        kind = first["kind"]
        cases = [h for h in hits if h["kind"] == kind]
        subject = stocks[first["code"]] + "，"
        if p is not None:
            subject += f"以 {p:.3%} 为参照，在上下 2 个百分点内"
        refs = "".join(f"[{i+1}]" for i in range(len(cases)))
        if kind == "forecast":
            up = sum(d["up"] for d in cases)
            body = f"{subject}取到 {len(cases)} 条历史预测，其中 {up} 次相邻开盘上涨。{refs}"
            for i, pair in enumerate(hits[len(cases):], start=len(cases)+1):
                j = next(j for j, h in enumerate(cases, 1) if h["day"] == pair["day"])
                label = "上涨" if cases[j-1]["up"] else "未上涨"
                outcome = "净亏" if pair["pnl"] < 0 else "净赚" if pair["pnl"] > 0 else "盈亏"
                body += (f" {pair['day']} 的信号对应开盘{label} [{j}]，回放持有至 {pair['available']}，"
                         f"扣费后{outcome} {abs(pair['pnl']):.2f} 元 [{i}]。")
            return body, ["相邻开盘的方向和整笔持仓扣费后的盈亏是两个指标。",
                          "相似度只看同一只股票的模型概率，行业环境和持仓天数可能不同。"]
        return (f"{subject}查到 {len(cases)} 笔历史回放，扣费后净盈亏为 "
                + "、".join(f"{d['pnl']:+.2f} 元 [{i}]" for i,d in enumerate(cases, 1)) + "。",
                ["持有时间和交易费用都会影响配对结果。", "这些回放按历史成交假设计算，未计入本期账户。"])
    if first["kind"] == "quality":
        return " ".join(f"{h['text']} [{i}]" for i, h in enumerate(hits, 1)), [
            "可另查同一天的盘前预案核对选股理由。", "实际模拟成交须以当天的成交记录为准。"]
    if first["kind"] == "balance":
        options = ["累计净盈亏已经扣除账本所列费用。", "权益变化包含持仓估值变化，浮盈亏已计入。"]
    elif first["kind"] == "rule":
        options = ["这是预设的检查条件，是否触发要看当日的风险记录。", "规则说明本身不能证明当天发生了风险事件。"]
    elif first["kind"] == "trade":
        options = ["买卖费用按账本核算，配对盈亏以已确认的记录为准。", "拟定的交易和已核实的成交分开记录。"]
    else:
        options = ["判断有没有成交，还要核对当日模拟交易流水。", "计划受当日交易条件约束，不能据此推算已实现盈亏。"]
    return first["text"] + " [1]", options


def answer(path: Path, question: str, *, asof=None, generate=local_generate) -> dict:
    q = unicodedata.normalize("NFKC", question.strip())
    if not q or len(q) > 100:
        raise ValueError("请输入 1 至 100 字")
    if match := re.search(r"截至\s*(\d{4}-\d{2}-\d{2})", q):
        limit = str(date.fromisoformat(match[1]))
        asof = min(limit, asof) if asof else limit
        q = q.replace(match[0], "")
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        current, names = db.execute("SELECT * FROM config").fetchone()
        cutoff = min(current, str(date.fromisoformat(asof))) if asof else current
        count = db.execute("SELECT count(*) FROM facts WHERE available<=?", (cutoff,)).fetchone()[0]
        stocks = json.loads(names)
        hits, p = _find(db, q, stocks, cutoff)
    result = dict(asof=cutoff, count=count, hits=hits, mode="本机检索",
                  answer="未查到符合条件的已核实记录。可指定一只样本股、市场或日期再查。")
    if not hits:
        return result
    body, choices = _summary(hits, p, stocks)
    prompt = ("你是模拟交易复盘员。阅读证据，为本次摘要选一句最贴切的解读，按指定 JSON 格式输出。\n"
              + "\n".join(f"[{i}] {h['text']}" for i,h in enumerate(hits, 1))
              + "\n摘要：" + body + "\n可用解读：" + " ".join(choices))
    try:
        insight = generate(prompt, choices) if generate else None
    except Exception:
        insight = None
    valid = isinstance(insight, str) and insight in choices
    result["mode"] = "本机 Qwen3 · 约束选句" if valid else "离线证据摘要"
    result["answer"] = body + " " + (insight if valid else choices[0])
    if hits[0]["kind"] in ("forecast", "replay"):
        result["answer"] += "少量历史样本不能估算本期胜率。"
    return result


def markdown(result: dict):
    rows = ["## 历史检索 · RAG", ""]
    if result.get("focus"):
        link = f" [封存信号](../{result['reference']})" if "reference" in result else ""
        rows.extend([result["focus"] + link, ""])
    rows += [result["answer"], "",
            f"截至 {result['asof']} · {result['count']:,} 条证据 · {result['mode']} · 仅供复盘，不改变委托。", ""]
    for i, h in enumerate(result["hits"], 1):
        links = " · ".join(f"[{s.split('/')[-1]}](../{s})" for s in h["sources"])
        rows.extend([f"{i}. **{LABELS[h['kind']]}**　{h['text']} {links}"])
    return "\n".join(rows) + "\n"
