"""将实验 002 的分组汇总绘成离线 SVG。用法见 python3 -B chart.py -h。"""

import argparse
from html import escape
import json
from math import ceil, floor, isfinite, log10
from pathlib import Path


INK, MUTED, LINE = "#152F43", "#486173", "#D4E0E5"
COLORS = {"A": "#006F68", "B": "#4655A5"}
PERIODS = {"2024-25": "2024–2025 年", "2026": "2026 年至 12 月 25 日"}
TITLE = "换一批股票，原有模型还能用吗？"


def number(x):
    """显示原始 Brier 差值，微小非零数不舍入成零。"""
    if x == 0:
        return "0"
    return f"{x:+.6f}" if abs(x) >= 1e-5 else f"{x:+.3e}"


def render(summary: dict) -> str:
    rows = []
    for group in COLORS:
        for period, label in PERIODS.items():
            row = summary["groups"][group][period]
            if not all(type(row[k]) is int and row[k] > 0 for k in ("stocks", "pairs", "days")):
                raise ValueError(f"{group} {period} 缺少有效样本")
            stocks, days, pairs = row["stocks"], row["days"], row["pairs"]
            if stocks > 100 or not max(stocks, days) <= pairs <= stocks * days:
                raise ValueError(f"{group} {period} 股票数、配对数与天数不符")
            lo, delta, hi = (row[k] for k in ("lo", "delta", "hi"))
            if (
                not all(
                    type(v) in (float, int) and isfinite(v) and abs(v) <= 1 for v in (lo, delta, hi)
                )
                or lo > hi
            ):
                raise ValueError(f"{group} {period} Brier 差或区间无效")
            counts = f"{stocks} 只 · {days} 日 · {pairs:,} 对"
            rows.append((group, label, counts, lo, delta, hi))

    # 横轴对称，四行共用比例尺。刻度步长向上取整，确保两端区间不被截断。
    extent = max(abs(v) for row in rows for v in row[-3:]) or 0.0002
    unit = 10 ** floor(log10(max(extent / 2, 1e-300)))
    step = ceil(extent / (2 * unit)) * unit

    def x(value):
        return round(540 + 104 * value / step, 2)

    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1100" height="708" '
        'viewBox="0 0 1100 708" role="img" aria-labelledby="title desc">',
        f'<title id="title">{TITLE}</title>',
        '<desc id="desc">冻结图模型减去只看个股模型的 Brier 分数。负值表示图模型的预测误差更小。'
        "每组每期按日等权汇总，横线表示按 20 个交易日分块估计的区间。</desc>",
        '<rect width="1100" height="708" fill="#fff"/>',
        '<g font-family="Arial, Noto Sans CJK SC, Microsoft YaHei, PingFang SC, sans-serif">',
    ]

    def text(px, y, value, size=17, color=INK, anchor="start", bold=False):
        svg.append(
            f'<text x="{px}" y="{y}" font-size="{size}" fill="{color}" '
            f'text-anchor="{anchor}" font-weight="{700 if bold else 400}">'
            f"{escape(str(value))}</text>"
        )

    def line(x1, y1, x2, y2, color=LINE, width=1):
        svg.append(
            f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" '
            f'stroke="{color}" stroke-width="{width}"/>'
        )

    def point(px, y, color):
        svg.append(
            f'<circle cx="{px}" cy="{y}" r="8" fill="{color}" stroke="white" stroke-width="2"/>'
        )

    text(36, 39, "实验 002   /   沪深股票   /   跨股票历史检验", 16, COLORS["A"], bold=True)
    text(1064, 39, "A、B 两组各预选 100 只，另保留 93 只", 16, MUTED, "end")
    text(36, 89, TITLE, 33, bold=True)
    text(
        36,
        126,
        "Brier 分数越低，概率预测误差越小。下图用冻结图模型的分数减去只看个股模型的分数。",
        19,
        MUTED,
    )

    line(36, 152, 1064, 152)
    text(36, 188, "分组与检验期", 18, bold=True)
    text(433, 188, "负值 · 图模型更好", 17, INK, "middle", True)
    text(647, 188, "正值 · 个股模型更好", 17, INK, "middle", True)
    text(928, 188, "日等权差值与区间", 18, INK, "middle", True)

    for y in (205, 365):
        svg.append(f'<rect x="26" y="{y}" width="1048" height="80" fill="#F3F7F9"/>')
    line(36, 365, 1064, 365)
    for i in range(-2, 3):
        px = x(i * step)
        line(px, 205, px, 525, INK if i == 0 else LINE, 2 if i == 0 else 1)
        caption = f"{i * step:+.2g}" if i else "0"
        text(px, 551, caption, 16, INK if i == 0 else MUTED, "middle", i == 0)

    for idx, (group, label, counts, lo, delta, hi) in enumerate(rows):
        y, color = 245 + idx * 80, COLORS[group]
        text(36, y + 7, f"{group} 组", 21, color, bold=True)
        text(103, y - 6, label, 18, bold=True)
        text(103, y + 21, counts, 16, MUTED)
        line(x(lo), y, x(hi), y, color, 4)
        for end in (lo, hi):
            line(x(end), y - 9, x(end), y + 9, color, 2.5)
        point(x(delta), y, color)
        text(928, y - 4, number(delta), 22, color, "middle", True)
        text(928, y + 22, f"[{number(lo)}, {number(hi)}]", 17, MUTED, "middle")

    point(45, 586, INK)
    text(64, 592, "同股同日配对，先按股票等权，再按日期等权", 16, MUTED)
    line(497, 586, 535, 586, INK, 3)
    for end in (497, 535):
        line(end, 579, end, 593, INK, 2)
    text(548, 592, "20 个交易日分块重采样的 95% 区间", 16, MUTED)
    line(826, 574, 826, 598, INK, 2)
    text(840, 592, "零线表示两种模型误差相同", 16, MUTED)

    cross = sum(lo <= 0 <= hi for _, _, _, lo, _, hi in rows)
    svg.append('<rect x="26" y="619" width="1048" height="64" rx="8" fill="#102F43"/>')
    text(47, 659, f"4 个区间中有 {cross} 个包含零", 21, "#C5F4E7", bold=True)
    text(
        1052,
        657,
        "包含零时，优劣方向仍有不确定性。这里只比较预测误差，未评估交易收益。",
        17,
        "#FFFFFF",
        "end",
    )
    svg.append("</g></svg>")
    return "\n".join(svg) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path, help="含 A、B 两组汇总数据的 JSON")
    parser.add_argument("output", type=Path, help="输出 SVG 的路径")
    args = parser.parse_args()
    args.output.write_text(render(json.loads(args.summary.read_bytes())), encoding="utf-8")
