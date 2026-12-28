"""只处理实验衍生表、首日预案及已封存账本。问答与原始行情不回流。"""
import argparse
import json
from pathlib import Path
import tempfile

import portfolio
import rag
from rag_paper import paper_documents, SEED, FIRST
from rag_replay import replay_documents

ROOT = Path(__file__).resolve().parents[2]


def rules():
    for key, (name, _) in portfolio.MARKETS.items():
        extra = ("不使用境内公告筛查。卖款待交收时不确认配对盈亏。" if key == "hk" else
                 "候选股公告未核清或发现指定灾害、不可抗力、停产风险时，暂停该股新开仓。")
        yield dict(id="rule:"+key, code="", prob=None, kind="rule", day=FIRST, available=FIRST,
                   market=name, text=f"{name}风险规则。若沪深样本中至少 6 只跌幅达到 3%，暂停新增仓位，卖出仍单独核验。"
                   + extra + "近 20 个自然日确认至少 5 笔且平均净收益率非正时，开仓概率门槛由 50% 调至 52%。",
                   sources=["experiments/001/decisions.py", "experiments/001/learning.py"])


def balances(snapshot, source):
    """直接引用与日报核对过的组合、市场权益，避免把单笔盈亏当作账户回报。"""
    day, phase = snapshot["day"], snapshot["phase"]
    for data in [snapshot, *snapshot["markets"]]:
        name = data.get("name", "组合")
        initial = data.get("capital", 100000)
        stale = "部分估值待核。" if data["stale"] else ""
        text = (f"{day} {phase}，{name}权益 {data['equity']:,.2f} 元，当日盈亏 {data['day_pnl']:+,.2f} 元。"
                f"累计净盈亏 {data['net_pnl']:+,.2f} 元，收益率 {data['net_pnl']/initial:+.2%}，"
                f"其中浮盈亏 {data['unrealized']:+,.2f} 元。累计费用 {data['fees']:,.2f} 元。"
                f"股票市值占组合 {data['held']/snapshot['equity']:.2%}，可用资金 {data['available']:,.2f} 元。{stale}")
        yield dict(id=f"balance:{day}:{phase}:{name}", market=name, code="", day=day,
                   available=day, prob=None, kind="balance", sources=[source], text=text)


def rebuild(path: Path, rows: list[dict], day: str, *, intraday=()):
    if not rows or rows[0]["day"] != SEED or any(r["day"] > day for r in rows):
        raise ValueError("账本与检索截点不符")
    opening = json.loads((ROOT / f"reports/{FIRST}-preopen.json").read_bytes()) if day >= FIRST else None
    docs = replay_documents(ROOT) + paper_documents(rows, opening) + list(rules())
    if opening:
        docs.extend(balances(opening, f"reports/{FIRST}-preopen.json"))
    for i, row in enumerate(rows[1:], 1):
        snapshot, _ = portfolio.build(row, rows[:i])
        docs.extend(balances(snapshot, f"paper/{row['day']}.json"))
    rag.build(path, docs + list(intraday), portfolio.STOCKS, day)


def review(path: Path, rows: list[dict], day: str, generate=rag.local_generate):
    """日常只按封存后的信号选取复盘对象，不按模拟盈亏选股。"""
    rebuild(path, rows, day)
    row = rows[-1]
    seed = row["day"] == SEED and day == FIRST
    if row["signals"] and not row["status"] and (row["main"]["day"] == day or seed):
        scores = row["signals"]
        code = min(scores, key=lambda c: (-scores[c], c))
        p = scores[code]
        result = rag.answer(path, f"{code} {p*100:.12f}% 相近信号", generate=generate)
        result["focus"] = (f"以{portfolio.STOCKS[code]}（{code}）为参照。"
                           f"沪深产业图在 {row['main']['day']} 的最高评分为 {p:.3%}。")
        result["reference"] = f"paper/{row['day']}.json"
    else:
        result = rag.answer(path, "本期成交", generate=generate)
        if not result["hits"]:
            result = rag.answer(path, "沪深 风险", generate=generate)
        result["focus"] = "当日没有新的沪深评分，复查最近的本期模拟成交或沪深风险依据。"
    return result


def snapshot(result, output):
    """可复现的首日盘前示例。仅用仓库中已有的资料。"""
    md = f"""# {FIRST} · 盘前信号与历史结果

{rag.markdown(result)}
## 如何读这组证据

```mermaid
flowchart LR
    A["封存的沪深首选与评分"] --> B["找同一只股票最接近的三次历史评分"]
    B --> C["查随后相邻两次开盘的方向"]
    B --> D["按信号日和代码核实有无完整交易"]
    D --> E["核对进出价格、费用、现金和持仓"]
    C --> F["分别展示方向和整笔交易结果"]
    E --> F
```

评分距离相同则优先采用较近的记录。只取概率相差不超过两个百分点的至多三例。先选样本，再查对应的完整持仓，未配对的样本不推算盈亏。回放是事后重建的模拟结果，不计入十万元账户。

[检索结果数据]({FIRST}-rag.json) · [盘前预案]({FIRST}-preopen.md) · [检索脚本](../experiments/001/rag.py) · [生成脚本](../experiments/001/rag_build.py)
"""
    output.mkdir(exist_ok=True, parents=True)
    (output/f"{FIRST}-rag.md").write_text(md)
    (output/f"{FIRST}-rag.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)+"\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="从公开实验表重现首日检索示例")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--offline", action="store_true", help="只用证据模板，跳过本机模型")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as td:
        rows = [json.loads((ROOT/f"paper/{SEED}.json").read_bytes())]
        result = review(Path(td)/rag.INDEX, rows, FIRST, None if args.offline else rag.local_generate)
        snapshot(result, args.output)
        print(result["mode"], result["answer"])
