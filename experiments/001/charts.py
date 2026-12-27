"""Standalone SVG for the A-share research log. No fonts or scripts are fetched."""

from html import escape
from math import isfinite
from unicodedata import east_asian_width

INK, MUTED, LINE = "#142E40", "#486177", "#DBE5EC"
TEAL, UP, DOWN = "#116889", "#C42D44", "#007B5C"


def _label(value, units):
    n = 0
    for i, char in enumerate(value):
        n += 2 if east_asian_width(char) in "WFA" else 1
        if n > units:
            return value[:i - 1] + "…"
    return value


def _percent(value):
    if value == 0:
        return "0.00%"
    if abs(value) < 0.00005:
        return "+<0.01%" if value > 0 else "−<0.01%"
    if abs(value) >= 1e4:
        return f"{value * 100:+.1e}%"
    return f"{value:+.2%}"


def _color(value):
    return UP if value > 0 else DOWN if value < 0 else MUTED


def render(day: str, series: list[tuple[str, float]], changes: dict[str, float | None],
           weekly: bool, title: str = "模拟账户") -> str:
    """Equity points are in chronological order, changes are fractions, not percents."""
    if any(not isfinite(v) for _, v in series):
        raise ValueError("账户权益必须是有限值")
    rows = [(k, v if v is not None and isfinite(v) else None) for k, v in changes.items()]
    rows.sort(key=lambda row: (row[1] is None, -(row[1] or 0)))
    height = 384 + max(len(rows), 1) * 34 + 24
    period = "区间" if title == "历史回放" else ("本周" if weekly else "当日")
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="960" height="{height}" '
           f'viewBox="0 0 960 {height}" role="img" aria-labelledby="name desc">',
           f'<title id="name">{escape(day)} · {escape(title)}权益及{period}样本股涨跌幅</title>',
           '<desc id="desc">权益单位为元。每个行业取一只样本股，右侧红色表示上涨，左侧绿色表示下跌。</desc>',
           '<rect width="100%" height="100%" rx="14" fill="#FFFFFF"/>',
           '<g font-family="Arial, Noto Sans CJK SC, Microsoft YaHei, sans-serif">']

    def text(x, y, value, size=16, color=INK, anchor="start", bold=False):
        weight = 700 if bold else 400
        svg.append(f'<text x="{x}" y="{y}" fill="{color}" font-size="{size}" '
                   f'text-anchor="{anchor}" font-weight="{weight}">{escape(str(value))}</text>')

    def line(x1, y1, x2, y2, color=LINE):
        svg.append(f'<path d="M{x1} {y1} L{x2} {y2}" stroke="{color}" fill="none"/>')

    text(30, 38, _label(title, 32) + " · 账户权益" if title != "模拟账户"
         else "模拟账户 · 权益走势", 23, bold=True)
    text(928, 37, day, 18, MUTED, "end")
    if series:
        dates, values = zip(*series)
        first, last = values[0], values[-1]
        text(30, 78, f"最新权益  {last:,.2f} 元", 21, TEAL, bold=True)
        if len(values) == 1:
            text(928, 78, "仅有一个观测点，暂无区间变化", 16, MUTED, "end")
        else:
            delta = last - first
            extra = f"（{_percent(delta / first)}）" if first > 0 else ""
            text(928, 78, f"图示区间变化  {delta:+,.2f} 元{extra}", 18, _color(delta), "end", True)
        lo, hi = min(values), max(values)
        mid = (lo + hi) / 2
        half = max((hi - lo) * 0.59, 0.01)
        for y, value in [(108, mid + half), (173, mid), (238, mid - half)]:
            if lo == hi and y != 173:
                continue
            line(148, y, 925, y)
            text(135, y + 5, f"{value:,.2f}", 15, MUTED, "end")
        n = len(values)
        pts = [(148 + 777 * i / (n - 1) if n > 1 else 536,
                173 - 65 * (value - mid) / half) for i, value in enumerate(values)]
        coords = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        if n > 1:
            svg.append(f'<polygon points="148,238 {coords} 925,238" fill="#13789B" opacity=".09"/>')
            svg.append(f'<polyline points="{coords}" fill="none" stroke="{TEAL}" '
                       'stroke-width="2.7" stroke-linejoin="round"/>')
        for x, y in pts if n <= 9 else pts[-1:]:
            svg.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" stroke="white" '
                       f'stroke-width="1.5" fill="{TEAL}"/>')
        for i in sorted({round((n - 1) * t / 4) for t in range(5)}):
            anchor = "start" if i == 0 and n > 1 else "end" if i == n - 1 and n > 1 else "middle"
            text(round(pts[i][0]), 265, dates[i], 15, MUTED, anchor)
    else:
        text(480, 168, "暂无账户权益记录", 19, MUTED, "middle")
    line(30, 288, 930, 288)
    text(30, 324, period + "样本股涨跌幅", 22, bold=True)
    text(928, 324, "每个行业取一只股票，涨跌幅仅反映该样本", 16, MUTED, "end")
    peak = max((abs(v) for _, v in rows if v is not None), default=0)
    center, span = 508, 285
    text(30, 358, "行业样本", 15, MUTED)
    text(center, 358, "0%", 15, MUTED, "middle")
    text(928, 358, "涨跌幅", 15, MUTED, "end")
    if peak:
        text(center - span, 358, _percent(-peak), 15, DOWN)
        text(center + span, 358, _percent(peak), 15, UP, "end")
    if not rows:
        text(480, 395, "本期无报价", 16, MUTED, "middle")
    for i, (label, value) in enumerate(rows):
        y = 389 + i * 34
        svg.append(f'<g><title>{escape(label)}</title>')
        if i % 2 == 0:
            svg.append(f'<rect x="19" y="{y - 16}" width="922" height="32" rx="5" fill="#F4F8FB"/>')
        text(30, y + 6, _label(label, 20), 17)
        if value is not None:
            color = _color(value)
            w = abs(value) / peak * span if peak else 0
            if w:
                x = center - w if value < 0 else center
                svg.append(f'<rect x="{x:.2f}" y="{y - 8}" width="{w:.2f}" height="16" '
                           f'rx="3" fill="{color}"/>')
            text(928, y + 6, _percent(value), 17, color, "end", True)
        else:
            text(928, y + 6, "无报价", 16, MUTED, "end")
        svg.append('</g>')
    if rows:
        line(center, 371, center, 372 + 34 * len(rows), "#8DA5B6")
    return "\n".join(svg + ["</g></svg>\n"])
