"""One read-only frame. No terminal I/O, cursor movement or system probes."""
from datetime import datetime, timedelta, timezone
import math
import unicodedata


CN = timezone(timedelta(hours=8))
MISSING = "—"
BOLD, TEAL, WARNING = "1", "1;36", "1;33"


def _clean(value):
    # Keep terminal control codes, including embedded escape sequences, inert.
    return "".join(c if c.isprintable() else " " for c in str(value or "")).strip()


def _cells(text):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in text if not unicodedata.combining(c))


def _fit(text, width):
    if width <= 0:
        return ""
    used = _cells(text)
    if used <= width:
        return text + " " * (width - used)
    end = used = 0
    for c in text:
        size = _cells(c)
        if used + size >= width:
            break
        used += size
        end += 1
    return text[:end] + "…" + " " * (width - used - 1)


def _num(x, digits=2, suffix="", signed=False):
    if type(x) not in (float, int) or not math.isfinite(x):
        return MISSING
    return ("+" if signed and x > 0 else "") + f"{x:,.{digits}f}" + suffix


def _age(now, value):
    def parse(stamp):
        dt = datetime.fromisoformat(stamp)
        return dt if dt.tzinfo else dt.replace(tzinfo=CN)
    try:
        return (parse(now) - parse(value)).total_seconds()
    except (ValueError, TypeError):
        return math.inf


class _Page:
    """Rank lines by importance, retaining their reading order on short displays."""
    def __init__(self, width):
        self.margin = " " if width >= 48 else ""
        self.width = max(1, width - len(self.margin) - 1)
        self.lines = []

    def add(self, text, priority=5, style=""):
        self.lines.append((priority, text, style))

    def section(self, title, caption="", priority=5):
        if _cells(title + caption) + 5 > self.width:
            caption = ""
        room = self.width - _cells(title + caption) - 4
        rule = "─" * max(1, room)
        self.add(f"▌ {title} {rule} {caption}", priority, TEAL)

    def finish(self, height, color):
        keep = sorted(range(len(self.lines)), key=lambda i: self.lines[i][0])[:height]
        output = []
        for i in sorted(keep):
            _, text, style = self.lines[i]
            text = _fit(text, self.width).rstrip()
            if color and style:
                text = f"\033[{style}m{text}\033[0m"
            output.append(self.margin + text)
        return "\n".join(output)


def _timers(page, timers, now):
    def upcoming(t):
        stamp = _clean(t.get("next"))
        if not t.get("active") or not stamp or stamp == MISSING:
            return False
        return stamp >= now[5:] or (now[5:7] == "12" and stamp.startswith("01-"))

    active = [t for t in timers if upcoming(t)]
    if active:
        # Timer timestamps omit the year. January follows December.
        t = min(active, key=lambda t: (t["next"] < now[5:], t["next"]))
        page.add(f"下次触发  {_clean(t['next'])}  {_clean(t.get('label'))}", 1, BOLD)
    else:
        page.add("下次触发  暂无已确认的时间", 1, WARNING)
    for t in timers:
        label, result = _clean(t.get("label")), _clean(t.get("result")) or MISSING
        enabled = t.get("active") is True
        issue = not enabled or result == "失败"
        nxt = _clean(t.get("next")) if upcoming(t) else "待更新" if enabled else "未启用"
        last = _clean(t.get("last")) or MISSING
        line = f"  {_fit(label, 8)}    下次 {_fit(nxt or MISSING, 14)}    上次 {_fit(last, 14)}  {result}"
        if page.width < 68:
            line = f"  {label}  {nxt or MISSING}  上次{result}"
        page.add(line, 2 if issue else 6, WARNING if issue else "")


def _market(page, m, day, now, stale, active):
    name = _clean(m.get("name"))
    stock = _clean(m.get("stock") or m.get("code"))
    status = _clean(m.get("status")) or "待核验"
    unit, digits = ("港元", 3) if name == "港股通" else ("元", 2)
    sides = {"buy": "买入", "sell": "卖出"}
    side = sides.get(m.get("side"), "")
    order = ""
    if side:
        limit = _num(m.get("limit"), digits, unit)
        price = f"限价 {limit}" if limit != MISSING else "限价待核"
        order = f"{side} {_num(m.get('qty'), 0)} 股  {price}"
    title = f"{_fit(name, 6)}  {_fit(status, 12)}  {_fit(stock, 12)}  {order}"
    if page.width < 65:
        title = " ".join((name, status, stock))
        if order:
            short = f"{side[0]}{_num(m.get('qty'), 0)}股 " + (f"@{limit}" if limit != MISSING else "限价待核")
            if _cells(title + " " + short) <= page.width:
                title += " " + short
            else:
                page.add(title, 2, BOLD)
                title = "  " + short
    elif m.get("time"):
        title += "  " + _clean(m["time"])
    page.add(title, 2, BOLD)
    for f in m.get("fills") or []:
        action = sides.get(f.get("side"), "")
        qty, price = _num(f.get("qty"), 0), _num(f.get("price"), digits, unit)
        page.add(f"  模拟成交  {_clean(f.get('time'))}  {action} {qty} 股 × {price}", 2, TEAL)
    quote_time = _clean(m.get("quote_time"))
    mark = _num(m.get("mark"), digits, unit)
    if mark != MISSING and quote_time:
        line = f"  观察价 {mark}  {quote_time}"
        if stale or not 0 <= _age(now, f"{day} {quote_time}") <= 180:
            page.add(line + "  行情过期", 3, WARNING)
        else:
            pnl = _num(m.get("pnl"), 2, unit, signed=True)
            page.add(line + (f"  毛浮盈亏 {pnl}" if pnl != MISSING else ""), 3)
    elif active and stock:
        page.add("  暂无有效行情", 4)
    reason = _clean(m.get("reason"))
    if reason:
        page.add("  " + reason, 6)


def _book(page, portfolio):
    p = portfolio
    if not p:
        page.add("账本  暂无可核验的账户记录", 3, WARNING)
        return
    page.section(_clean(p.get("phase")) or "账户账本", _clean(p.get("day")) + "  人民币", 3)
    equity, held = p.get("equity"), p.get("held")
    ratio = MISSING
    if _num(equity) != MISSING and equity > 0 and _num(held) != MISSING:
        ratio = _num(held / equity * 100, 2, "%")
    cash = _num(p.get("available"))
    pnl = _num(p.get("day_pnl"), signed=True)
    net = _num(p.get("net_pnl"), signed=True)
    flag = "估值待核  " if p.get("stale") else ""
    balance = f"{flag}总权益 {_num(equity)}    仓位 {ratio}"
    detail = f"可用 {cash}    持仓 {_num(held)}    待交收 {_num(p.get('pending_value'))}"
    profits = f"当日净盈亏 {pnl}    累计净盈亏 {net}"
    costs = f"累计费用 {_num(p.get('fees'))}    成交 {_num(p.get('trade_count'), 0)} 笔"
    for main, extra, style in ((balance, detail, BOLD), (profits, costs, "")):
        if _cells(main + extra) + 4 <= page.width:
            page.add(main + "    " + extra, 3, style)
        else:
            page.add(main, 3, style)
            page.add(extra.replace("    ", "  "), 5)


def _review(page, model, north_paused=False):
    page.section("选股与独立复核", "GPT 仅做盘后核账")
    strategy = "选股  沪深 产业链逻辑回归    北交所 历史频率    港股通 日内模型"
    if page.width < _cells(strategy):
        strategy = "沪深产业链  北交所历史频率  港股通日内"
    if north_paused:
        strategy = "沪深产业链  北交所暂停  港股通日内"
    page.add(strategy, 4)
    name = _clean(model.get("name")) or MISSING
    effort = _clean(model.get("effort")) or MISSING
    page.add(f"复核配置  {name} · {effort}", 3, BOLD)
    status = _clean(model.get("status"))
    verified = model.get("verified") is True
    note = _clean(model.get("note"))
    if verified:
        evidence = "有执行凭据"
    else:
        evidence = "暂无本次执行凭据"
        if status not in ("等待复核", "复核中", "本次未完成", "未启动", "未运行"):
            status, note = "待核验", ""
    at = _clean(model.get("at")) or MISSING
    when = "    " + at if at != MISSING else ""
    page.add(f"复核状态  {status or MISSING}    {evidence}{when}", 2, "" if verified else WARNING)
    if note:
        page.add(("复核摘要  " if verified else "提示  ") + note, 4)


def _machines(page, nodes, now):
    page.section("双机运行", "资源读数不代表模型已执行")
    by_name = {n.get("name"): n for n in nodes}
    for key, role in (("A", "调度"), ("B", "训练")):
        node = by_name.get(key, {})
        title = f"{key}  {role}"
        if not node.get("online"):
            page.add(title + ("  离线" if node else "  暂无读数"), 4, WARNING)
            continue
        # 两台机器的采样时钟可能有秒级偏差。行情时间不采用该容差。
        stale = not -3 <= _age(now, node.get("updated")) <= 60
        throttle = node.get("throttle")
        status = "数据延迟" if stale else "降频" if throttle is True else "在线"
        cpu, gpu, ram, disk = (_num(node.get(k + "_pct"), 0, "%") for k in ("cpu", "gpu", "ram", "disk"))
        temp, soc = (_num(node.get(k + "_c"), 0, "°C") for k in ("gpu", "soc"))
        line = f"{title}  {_fit(status, 8)}  CPU {_fit(cpu, 4)}  GPU {_fit(gpu, 4)} {temp}"
        if page.width >= 76:
            line += f"  内存 {_fit(ram, 4)}  硬盘 {_fit(disk, 4)}  芯片 {soc}"
        if page.width >= 94:
            limited = "是" if throttle is True else "否" if throttle is False else MISSING
            line += f"  降频 {limited}"
        page.add(line, 4, WARNING if stale or throttle is True else "")


def render(state: dict, width: int, height: int, *, color=True) -> str:
    """Return a single frame, leaving the last column free to avoid autowrap."""
    if width <= 1 or height < 1:
        return ""
    page = _Page(width)
    now = _clean(state.get("now"))
    data = state.get("intraday") or {}
    day = _clean(data.get("day"))
    phase = _clean(data.get("phase")) or "等待快照"
    stamp = _clean(data.get("updated"))
    markets = data.get("markets") or []
    count = sum(len(m.get("fills") or []) for m in markets)
    active = phase in ("盘前申报", "开盘竞价", "盘中跟踪", "收盘竞价")
    missed_start = phase == "盘前计划" and day == now[:10] and now[11:16] >= "09:15"
    stale = missed_start or (active and (day != now[:10] or not 0 <= _age(now, stamp) <= 180))
    title = "纸面模拟  " + ((now[-8:] if page.width < 29 else now) or MISSING)
    if page.width >= 56:
        title = "RSI INVEST   " + title + "  北京时间"
    published = "最近发布 " + (_clean(state.get("published")) or MISSING)
    if page.width >= 84:
        title = _fit(title, page.width - _cells(published)) + published
    page.add(title, 0, TEAL)
    alarm = _clean(state.get("alarm"))
    if alarm:
        page.add("告警  " + alarm, 0, WARNING)
    state_label = "盘后已对账" if data.get("reconciled") else phase
    tag = "快照过期  " if stale else "历史记录  " if day and day < now[:10] else ""
    trades = f"模拟成交 {count} 笔" if markets else "等待交易记录"
    overview = f"{tag}{day}  {state_label}    {trades}"
    if page.width >= 77:
        overview = _fit(overview, page.width - 24) + f"快照 {stamp or MISSING}"
    page.add(overview, 1, WARNING if tag else BOLD)
    _timers(page, state.get("timers") or [], now)
    _book(page, (state.get("live") or {}).get("portfolio") or {})
    caption = "已核对，以盘后账本为准" if data.get("reconciled") else "模拟撮合待盘后核对，毛浮盈亏未扣费"
    page.section("市场委托与成交", caption, 4)
    for market in markets:
        _market(page, market, day, now, stale, active)
    north_paused = any(m.get("name") == "北交所" and m.get("status") == "暂停交易" for m in markets)
    _review(page, state.get("model") or {}, north_paused)
    _machines(page, state.get("nodes") or [], now)
    footer = "Q 关闭    只读模拟，不连接券商"
    if 64 <= page.width < 84:
        footer += "    " + published
    page.add(footer, 1, TEAL)
    return page.finish(height, color)
