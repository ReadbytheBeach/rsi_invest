"""用实验 003 的汇总 JSON 生成历史回放与两项规则的独立诊断图。"""
import argparse
from html import escape
import json
from math import isfinite
from pathlib import Path


INK, MUTED, LINE = "#132F42", "#486074", "#D6E2E6"
GREEN, RED, BLUE = "#006D62", "#A63F20", "#355596"
TITLE = "暂停新仓、等一天，有用吗？"
LABELS = {
    "fast": "原规则",
    "slow": "同股连续两天入选才买",
    "pace": "强信号快，弱信号等确认",
    "pause": "只用暂停新仓规则",
    "joint": "暂停与节奏两项合用",
}


def nonnegative(value, *, count=False):
    if type(value) not in (int, float) or not isfinite(value) or value < 0:
        raise ValueError("需要非负有限数")
    if count and type(value) is not int:
        raise ValueError("笔数和段数必须是整数")
    return value


def signed(value, *, percent=False):
    raw = f"{value:+.2%}" if percent else f"{value:+,.2f}"
    if raw[1:] in ("0.00", "0.00%"):
        return raw[1:]
    return raw.replace("-", "−")


def render(summary: dict) -> str:
    books, edge, pace = (summary[k] for k in ("books", "edge", "pace"))
    keys = [k for k in LABELS if k in books]
    if "fast" not in keys or len(keys) < 4:
        raise ValueError("至少需要原规则和三个对照方案")
    returns = [books[k]["net"] for k in keys]
    if not all(isfinite(v) for v in returns):
        raise ValueError("累计净收益率须为有限数")
    low, high = min(0, *returns), max(0, *returns)
    scale = 233 / (high - low or 1)
    zero = 295 - low * scale
    top = 198 + 54 * len(keys)
    height = top + 361
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="1120" height="{height}" '
        f'viewBox="0 0 1120 {height}" role="img" aria-labelledby="title description">',
        f'<title id="title">{TITLE}</title>',
        '<desc id="description">2010 至 2025 年策略回放。上方比较净收益、回撤与交易成本，'
        '下方分别检验暂停后的五日表现，以及改变买入节奏会放弃哪些已完成的回合。</desc>',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        '<g font-family="Arial, Noto Sans CJK SC, Microsoft YaHei, PingFang SC, sans-serif">',
    ]

    def text(x, y, value, size=17, color=INK, *, end=False, bold=False):
        anchor = "end" if end else "start"
        svg.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" '
                   f'font-weight="{700 if bold else 400}" text-anchor="{anchor}">'
                   f'{escape(str(value))}</text>')

    def rect(x, y, w, h, color, r=0):
        svg.append(f'<rect x="{x:.2f}" y="{y}" width="{w:.2f}" height="{h}" '
                   f'rx="{r}" fill="{color}"/>')

    text(34, 39, "实验 003   /   历史模拟   /   交易决策", 16, GREEN, bold=True)
    text(1086, 39, "2010–2025 年    ·    16 年回放", 17, MUTED, end=True)
    text(34, 89, TITLE, 34, bold=True)
    text(34, 125, "各组按自己的规则连续交易，比较全期扣费后的累计表现。下方分别检验暂停时机和买入节奏。", 18, MUTED)

    rect(26, 148, 1068, 50, INK)
    text(47, 180, "策略", 18, "#FFFFFF", bold=True)
    text(295, 180, "累计净收益率", 18, "#FFFFFF", bold=True)
    for x, label in ((784, "最大回撤"), (910, "成交笔数"), (1074, "费用（元）")):
        text(x, 180, label, 18, "#FFFFFF", end=True, bold=True)
    for i, key in enumerate(keys):
        row = books[key]
        y = 198 + 54 * i
        value = row["net"]
        color = GREEN if value > 0 else RED if value < 0 else INK
        if i % 2 == 0:
            rect(26, y, 1068, 54, "#F1F6F7")
        text(47, y + 34, LABELS[key], 18, bold=True)
        rect(min(zero, zero + value * scale), y + 18, abs(value) * scale, 18, color, 2)
        rect(zero - .75, y, 1.5, 54, "#7A919A")
        text(643, y + 34, signed(value, percent=True), 20, color, end=True, bold=True)
        text(784, y + 34, f'{nonnegative(row["dd"]):.2%}', 18, end=True)
        text(910, y + 34, f'{nonnegative(row["trades"], count=True):,}', 18, end=True)
        text(1074, y + 34, f'{nonnegative(row["fees"]):,.2f}', 18, end=True)
    rect(26, top, 1068, 1, LINE)

    # 两个诊断的分母不同。暂停状态看未来五日区间，节奏只看原规则已完成的回合。
    rect(26, top + 25, 523, 276, "#EFF5F9", 12)
    rect(571, top + 25, 523, 276, "#EEF6F3", 12)
    text(47, top + 65, "#11   暂停新仓后，风险更集中吗？", 21, BLUE, bold=True)
    text(47, top + 99, "未来 5 个交易日内，同时亏损且落后于个股对照的区间", 16, MUTED)
    for i, (key, label) in enumerate((("paused", "暂停"), ("active", "放行"))):
        row = edge[key]
        bad, n = (nonnegative(row[k], count=True) for k in ("bad", "n"))
        if bad > n:
            raise ValueError("亏损且落后的区间不能多于总区间")
        y = top + 149 + 48 * i
        text(47, y, label, 18, bold=True)
        rect(103, y - 14, 175, 14, "#D8E4EC", 4)
        if n:
            rect(103, y - 14, 175 * bad / n, 14, BLUE, 4)
        text(419, y, f"{bad:,} / {n:,} 段", 17, end=True)
        text(528, y, f"{bad / n:.1%}" if n else "无样本", 20, BLUE, end=True, bold=True)
    rect(47, top + 221, 481, 1, "#C9D9E3")
    text(47, top + 252, "历史区间并非独立样本，比例不能当作未来胜率。", 16, MUTED)

    saved = nonnegative(pace["saved"])
    missed = nonnegative(pace["missed"])
    skipped = nonnegative(pace["skipped"], count=True)
    text(592, top + 65, "#12   多等一天，避开和错过了什么？", 21, GREEN, bold=True)
    text(592, top + 99, f"原规则已完成的回合中，节奏规则会拦下 {skipped:,} 个。", 16, MUTED)
    for i, (name, amount, color) in enumerate((("避开的亏损", saved, GREEN), ("错过的收益", missed, RED))):
        y = top + 149 + 48 * i
        text(592, y, name, 18, bold=True)
        rect(707, y - 14, 173, 14, "#D6E6DF", 4)
        rect(707, y - 14, 173 * amount / (max(saved, missed) or 1), 14, color, 4)
        text(1073, y, f"{amount:,.2f} 元", 18, color, end=True, bold=True)
    rect(592, top + 221, 481, 1, "#BCD9CE")
    text(592, top + 256, "回合净差（避开减错过）", 17, bold=True)
    text(1073, top + 256, f"{signed(saved - missed)} 元", 21, end=True, bold=True)
    text(34, top + 338, "回合净差只统计原规则中被拦下的交易。改变入场时间后，持仓和后续交易也会变化，完整策略的差异请看上表。", 16, MUTED)
    svg.append("</g></svg>")
    return "\n".join(svg) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path, help="包含 books、edge、pace 的汇总 JSON")
    parser.add_argument("output", type=Path, help="要写入的 SVG 文件")
    args = parser.parse_args()
    args.output.write_text(render(json.loads(args.summary.read_bytes())), encoding="utf-8")
