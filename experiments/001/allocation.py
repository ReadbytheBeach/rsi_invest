"""One standalone SVG of the three paper accounts, using only the supplied snapshot."""

from html import escape
from math import cos, isfinite, sin, tau

INK, MUTED, LINE = "#132F45", "#50667A", "#DCE6ED"
MARKETS = ("#295D9B", "#7560B2", "#148879")
ASSETS = (("available", "可用现金", "#4585B1"),
          ("held", "持仓市值", "#14465A"),
          ("pending_value", "待交收", "#CD8B23"))


def _money(value, sign=False):
    if value == 0:
        return "0.00"
    return f"{value:+,.2f}" if sign else f"{value:,.2f}"


def _ratio(amount, total):
    if total <= 0:
        return "—"
    if 0 < amount < total * .00005:
        return "<0.01%"
    return f"{amount / total:.2%}"


def _color(amount, dark=False):
    if amount > 0:
        return "#FFABB1" if dark else "#B62A43"
    if amount < 0:
        return "#76E5BC" if dark else "#00725B"
    return "#FFFFFF" if dark else INK


def render(snapshot: dict) -> str:
    """Amounts are CNY. The capital split and current portfolio weights use different bases."""
    rows = snapshot["markets"]
    if len(rows) != 3:
        raise ValueError("需要三个市场的账户记录")
    capital = sum(row["capital"] for row in rows)
    total = snapshot["equity"]
    stale = snapshot["stale"] or any(row["stale"] for row in rows)
    for account in [dict(snapshot, capital=capital), *rows]:
        for key in ("equity", "held", "available", "pending_value", "day_pnl", "net_pnl",
                    "trade_count", "fees", "capital"):
            if not isfinite(account[key]):
                raise ValueError(f"金额缺失或非有限值 {key}")
    title = escape(f'{snapshot["day"]} · {snapshot["phase"]} · 虚拟账户资金与盈亏')
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="638" '
           'viewBox="0 0 1000 638" role="img" aria-labelledby="heading detail">',
           f'<title id="heading">{title}</title>',
           '<desc id="detail">左图为各市场分配的初始本金，右图为当前权益构成。'
           '下表列出各市场权益、持仓、交收和盈亏。金额单位为人民币元。</desc>',
           '<g font-family="Arial, Noto Sans CJK SC, Microsoft YaHei, sans-serif">']

    def rect(x, y, width, height, color, r=0):
        svg.append(f'<rect x="{x:.2f}" y="{y}" width="{width:.2f}" height="{height}" '
                   f'rx="{r}" fill="{color}"/>')

    def text(x, y, value, size=16, color=INK, anchor="start", bold=False):
        weight = 700 if bold else 400
        svg.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{size}" '
                   f'font-weight="{weight}" fill="{color}">{escape(str(value))}</text>')

    rect(0, 0, 1000, 638, "white", 16)
    rect(0, 0, 1000, 152, INK, 16)
    rect(0, 120, 1000, 32, INK)
    text(28, 38, "虚拟账户 · 资金与盈亏", 24, "white", bold=True)
    if stale:
        rect(300, 13, 105, 32, "#FFEAC1", 7)
        text(352, 35, "估值待核验", 16, "#824200", "middle", True)
    text(970, 37, f'{snapshot["day"]}   /   {snapshot["phase"]}', 18, "#DCEBFA", "end")
    rect(29, 57, 942, 1, "#355469")
    for x, key, label in [(29, "equity", "总权益（元）"), (295, "day_pnl", "当日净盈亏"),
                          (501, "net_pnl", "累计净盈亏"), (708, "fees", "累计成本"),
                          (882, "trade_count", "累计成交")]:
        amount = snapshot[key]
        pnl = key.endswith("_pnl")
        value = f"{amount:,} 笔" if key == "trade_count" else _money(amount, pnl)
        size = 32 if key == "equity" else 24
        text(x, 87, label, 16, "#BDD5E8")
        text(x, 126, value, size, _color(amount, True) if pnl else "white", bold=True)

    text(29, 193, "初始本金分配", 21, bold=True)
    rect(489, 180, 1, 187, LINE)
    svg.append(f'<circle cx="124" cy="290" r="76" fill="none" stroke="{LINE}" stroke-width="21"/>')
    angle = -tau / 4
    for i, row in enumerate(rows):
        amount, color = row["capital"], MARKETS[i]
        part = amount / capital if capital > 0 else 0
        if part > 0:
            # Two arc segments keep the full-circle case well defined.
            def point(t):
                return f"{124 + 76 * cos(t):.3f} {290 + 76 * sin(t):.3f}"
            middle, stop = angle + tau * part / 2, angle + tau * part
            svg.append(f'<path d="M{point(angle)} A76 76 0 0 1 {point(middle)} '
                       f'A76 76 0 0 1 {point(stop)}" fill="none" stroke="{color}" stroke-width="21"/>')
            angle = stop
        y = 243 + i * 55
        rect(237, y - 12, 12, 12, color, 3)
        label = row["name"] + ("（暂停）" if row.get("paused") else "")
        text(259, y, label, 17, bold=True)
        text(459, y, _ratio(amount, capital), 17, color, "end", True)
        text(259, y + 21, _money(amount), 16, MUTED)
    text(124, 283, "本金合计", 15, MUTED, "middle")
    text(124, 310, _money(capital), 19, INK, "middle", True)

    text(517, 193, "当前权益构成", 21, bold=True)
    text(971, 193, "实际仓位  " + _ratio(snapshot["held"], total), 19, INK, "end", True)
    rect(518, 213, 452, 17, LINE)
    left = 518
    for i, (key, label, color) in enumerate(ASSETS):
        value = snapshot[key]
        width = min(970 - left, 452 * max(value, 0) / total) if total > 0 else 0
        if width > 0:
            rect(left, 213, width, 17, color)
            left += width
        y = 268 + i * 46
        rect(519, y - 13, 12, 12, color, 3)
        text(544, y, label, 17)
        text(834, y, _money(value), 18, INK, "end", True)
        text(970, y, _ratio(value, total), 17, MUTED, "end")
        if i < 2:
            rect(518, y + 14, 452, 1, LINE)

    rect(28, 396, 944, 1, LINE)
    text(29, 430, "分市场明细", 21, bold=True)
    text(970, 430, "金额单位为人民币元，成交按单边笔数统计", 15, MUTED, "end")
    columns = [(210, "equity", "当前权益"), (324, "available", "可用现金"),
               (431, "held", "持仓市值"), (532, "pending_value", "待交收"),
               (626, "weight", "仓位"), (734, "day_pnl", "当日盈亏"),
               (841, "net_pnl", "累计盈亏"), (925, "fees", "成本"),
               (977, "trade_count", "成交")]
    text(28, 463, "市场", 15, MUTED)
    for x, _, label in columns:
        text(x, 463, label, 15, MUTED, "end")
    for i, row in enumerate(rows):
        y = 496 + i * 39
        if not i % 2:
            rect(16, y - 25, 968, 38, "#F0F6FA", 5)
        rect(28, y - 13, 5, 15, MARKETS[i], 2)
        text(41, y, row["name"], 16, INK, bold=True)
        if row["stale"]:
            text(92, y, "※", 15, "#A45600")
        for x, key, _ in columns:
            pnl = key.endswith("_pnl")
            if key == "weight":
                value = _ratio(row["held"], row["equity"])
            elif key == "trade_count":
                value = str(row[key])
            else:
                value = _money(row[key], pnl)
            color = _color(row[key]) if pnl else INK
            text(x, y, value, 16 if len(value) <= 10 else 14, color, "end", pnl)
    note = ("北交所预留现金计入可用现金，暂停期间不参与下单。" if any(row.get("paused") for row in rows)
            else "各市场仓位按持仓市值除以该市场权益计算。")
    text(28, 617, note + "待交收款已计入权益，暂不可用。", 15, MUTED)
    if stale:
        text(970, 617, "※ 估值待核验，盈亏为暂估", 15, "#914600", "end", True)
    return "\n".join(svg + ["</g></svg>\n"])
