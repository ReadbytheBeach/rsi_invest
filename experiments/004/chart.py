"""实验 004 的观察范围与历史检验图。仅读取本地汇总结果。"""

import argparse
from html import escape
import json
from math import ceil, floor, isfinite, log10
from pathlib import Path


TITLE = "扩大观察范围后，入选股票表现如何？"
INK, MUTED, LINE = "#142F43", "#455F73", "#D3E0E6"
TEAL, BLUE = "#006F63", "#375798"
PERIODS = {"2024-25": "2024–2025 年", "2026": "2026 年至 12 月 25 日"}


def _rows(summary):
    for key, label in PERIODS.items():
        r = summary["periods"][key]
        days, selected, scored, positive = (
            r[k] for k in ("days", "selected", "scored", "positive")
        )
        if not all(type(n) is int for n in (days, selected, scored, positive)) or not (
            0 <= positive <= days <= scored <= selected
        ):
            raise ValueError(f"{label} 的信号日或样本数无效")
        if not days:
            yield label, days, selected, scored, positive, None
            continue
        values = (r["lo"], r["delta"], r["hi"])
        if (
            not all(type(n) in (float, int) and isfinite(n) for n in values)
            or values[0] > values[2]
        ):
            raise ValueError(f"{label} 的超额收益或区间无效")
        yield label, days, selected, scored, positive, tuple(n * 10000 for n in values)


def _bp(value):
    if value == 0:
        return "0.00"
    return f"{value:+.2f}" if abs(value) >= 0.01 else f"{value:+.2g}"


def render(summary: dict) -> str:
    """返回可独立浏览的 SVG，原始收益率按小数输入。"""
    rows = list(_rows(summary))
    extent = max((abs(v) for *_, values in rows if values for v in values), default=0) or 1
    unit = 10 ** floor(log10(extent / 2))
    step = ceil(extent / (2 * unit)) * unit

    def x(bp):
        return round(671 + 75 * bp / step, 2)

    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1120" height="753" '
        'viewBox="0 0 1120 753" role="img" aria-labelledby="title description">',
        f'<title id="title">{TITLE}</title>',
        '<desc id="description">11 只股票保留在模拟范围。另加 199 只沪深股票做双源观察，'
        "其中 48 只分为 8 组重点观察，151 只用作背景。下图比较两个历史时段，"
        "正值表示入选股在次日开盘至收盘期间涨幅高于同组其他股票。</desc>",
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        '<g font-family="Arial, Noto Sans CJK SC, Microsoft YaHei, PingFang SC, sans-serif">',
    ]

    def text(px, y, value, size=17, color=INK, anchor="start", bold=False):
        svg.append(
            f'<text x="{px}" y="{y}" fill="{color}" font-size="{size}" '
            f'text-anchor="{anchor}" font-weight="{700 if bold else 400}">'
            f"{escape(str(value))}</text>"
        )

    def rect(px, y, width, height, color, r=0):
        svg.append(
            f'<rect x="{px}" y="{y}" width="{width}" height="{height}" fill="{color}" rx="{r}"/>'
        )

    def line(x1, y1, x2, y2, color=LINE, width=1):
        svg.append(
            f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" '
            f'stroke="{color}" stroke-width="{width}"/>'
        )

    def point(px, y, color):
        svg.append(
            f'<circle cx="{px}" cy="{y}" r="8" fill="{color}" stroke="#FFFFFF" stroke-width="2"/>'
        )

    text(34, 39, "实验 004   /   沪深股票观察", 17, TEAL, bold=True)
    text(1086, 39, "样本范围与历史检验", 17, MUTED, "end")
    text(34, 87, TITLE, 33, bold=True)

    rect(32, 115, 281, 177, INK, 12)
    text(54, 151, "原模拟范围", 18, "#C1E7E5", bold=True)
    text(54, 205, "11 只", 37, "#FFFFFF", bold=True)
    text(54, 258, "沪深 9 只  ·  港股通 2 只", 18, "#FFFFFF")

    rect(330, 115, 758, 177, "#EDF6F3", 12)
    text(354, 151, "新增沪深双源观察", 18, TEAL, bold=True)
    text(354, 205, "199 只", 37, INK, bold=True)
    line(563, 150, 563, 202, "#92BEB8", 2)
    for y, n, name in ((150, 48, "分成 8 组重点观察"), (202, 151, "用作市场背景")):
        line(563, y, 585, y, "#92BEB8", 2)
        text(604, y + 8, f"{n} 只", 23, TEAL, bold=True)
        text(709, y + 7, name, 19, INK)
    line(354, 229, 1064, 229, "#C3DDD7")
    text(354, 267, "每天每组最多选 1 只，合计最多 5 只。", 18, INK)
    text(1064, 267, "新增观察股不参与模拟委托", 18, TEAL, "end", True)

    text(34, 346, "入选股与同组其他股票的次日表现", 24, bold=True)
    text(1086, 344, "单位为基点（bp）   ·   1 bp = 0.01 个百分点", 16, MUTED, "end")
    text(
        34,
        383,
        "用下一交易日开盘至收盘的收益率，计算入选股减去同组其他股票等权平均值的差，再按信号日等权汇总。",
        17,
        MUTED,
    )
    line(32, 405, 1088, 405)
    text(43, 439, "检验期与信号日", 17, bold=True)
    text(309, 439, "入选 / 配对", 17, INK, "middle", True)
    text(442, 439, "超额为正", 17, INK, "middle", True)
    text(587, 439, "入选股落后", 16, MUTED, "middle")
    text(755, 439, "入选股领先", 16, MUTED, "middle")
    text(965, 439, "均值与 95% 区间", 17, INK, "middle", True)
    rect(32, 456, 1056, 83, "#F2F7F9")
    line(32, 622, 1088, 622)
    for i in range(-2, 3):
        px = x(i * step)
        line(px, 456, px, 622, LINE if i else INK, 1 if i else 2)
        text(px, 647, f"{i * step:+.2g}" if i else "0", 15, MUTED, "middle")

    for i, (label, days, selected, scored, positive, values) in enumerate(rows):
        y, color = 497 + 83 * i, (TEAL, BLUE)[i]
        text(43, y - 3, label, 17, color, bold=True)
        text(43, y + 22, f"有评分的信号日 {days:,} 天", 15, MUTED)
        text(309, y - 3, f"{selected:,} 次", 18, INK, "middle", True)
        text(309, y + 22, f"{scored:,} 对", 16, MUTED, "middle")
        if values is None:
            text(442, y + 5, "—", 17, MUTED, "middle")
            text(965, y + 5, "暂无评分", 17, MUTED, "middle")
            continue
        lo, delta, hi = values
        text(442, y - 3, f"{positive:,} 天", 18, INK, "middle", True)
        text(442, y + 22, f"{positive / days:.1%}", 16, MUTED, "middle")
        line(x(lo), y, x(hi), y, color, 4)
        for v in (lo, hi):
            line(x(v), y - 9, x(v), y + 9, color, 2.5)
        point(x(delta), y, color)
        text(965, y - 3, f"{_bp(delta)} bp", 21, color, "middle", True)
        text(965, y + 22, f"[{_bp(lo)}, {_bp(hi)}]", 16, MUTED, "middle")

    point(44, 675, INK)
    text(62, 681, "日均超额收益", 16, MUTED)
    line(227, 675, 263, 675, INK, 3)
    for end in (227, 263):
        line(end, 668, end, 682, INK, 2)
    text(277, 681, "按 20 个交易日分块估计的 95% 区间", 16, MUTED)
    text(1086, 681, "区间包含零时，领先或落后的方向仍不确定。", 16, MUTED, "end")
    text(34, 725, "历史检验未扣交易费用，组内收益差不代表模拟账户的交易收益。", 18, INK, bold=True)
    svg.append("</g></svg>")
    return "\n".join(svg) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path, help="包含两段历史检验结果的 JSON")
    parser.add_argument("output", type=Path, help="输出 SVG 路径")
    args = parser.parse_args()
    args.output.write_text(render(json.loads(args.summary.read_bytes())), encoding="utf-8")
