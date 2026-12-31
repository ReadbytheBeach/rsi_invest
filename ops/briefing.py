"""Three editable, offline PowerPoint pages from one sealed portfolio view."""
from datetime import datetime
import io
import json
import re
import sys
from unicodedata import east_asian_width
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED
from lxml import etree

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN, MSO_AUTO_SIZE
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Pt

NAVY, INK, MUTED = "0B3035", "11373A", "4D686B"
PAPER, WHITE, RULE = "F7F8F4", "FFFFFF", "CBDAD7"
GREEN, MINT, PALE = "006D60", "75E4BE", "DFF5EB"
BLUE, GOLD, FAINT = "89BAFF", "F7C570", "B3CFCD"
FONT = "Noto Sans CJK SC"


def box(s, x, y, w, h, color, shape=MSO_SHAPE.RECTANGLE):
    b = s.shapes.add_shape(shape, Pt(x), Pt(y), Pt(w), Pt(h))
    b.fill.solid()
    b.fill.fore_color.rgb = RGBColor.from_string(color)
    b.line.fill.background()
    b.shadow.inherit = False
    return b


def label(s, x, y, w, h, text, size=15, color=INK, strong=False, align="left"):
    t = s.shapes.add_textbox(Pt(x), Pt(y), Pt(w), Pt(h))
    tf = t.text_frame
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.word_wrap = False
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = {"left":PP_ALIGN.LEFT,"right":PP_ALIGN.RIGHT,"center":PP_ALIGN.CENTER}[align]
    p.space_after = p.space_before = Pt(0)
    r = p.add_run()
    r.text = str(text)
    r.font.name = FONT
    r.font.size = Pt(size)
    r.font.color.rgb = RGBColor.from_string(color)
    r.font.bold = strong
    prop = r._r.get_or_add_rPr()
    prop.set("lang", "zh-CN")
    east = OxmlElement("a:ea")
    east.set("typeface", FONT)
    prop.append(east)


def width(value):
    return sum(1 if east_asian_width(c) in "WFA" else .58 for c in value)


def fit(s, x, y, w, h, msg, size=15, **style):
    size = min(size, w / max(width(msg), 1) * .96)
    label(s, x, y, w, h, msg, size, **style)


def page(pres, data, num, title, dark=False):
    s = pres.slides.add_slide(pres.slide_layouts[6])
    bg = s.background.fill
    bg.solid()
    bg.fore_color.rgb = RGBColor.from_string(NAVY if dark else PAPER)
    main, muted = (WHITE,FAINT) if dark else (INK,MUTED)
    label(s,42,21,550,22,"RSI INVEST    /    中国股票模拟交易",13,MINT if dark else GREEN,True)
    label(s,566,21,352,22,data["day"]+"    /    "+data["phase"],13,muted,False,"right")
    box(s,42,55,876,1,"376064" if dark else RULE)
    fit(s,42,68,876,53,title,32,color=main,strong=True)
    box(s,42,488,876,1,"376064" if dark else RULE)
    label(s,42,497,780,22,"虚拟资金  ·  人民币计价  ·  模拟成交须核验证据",11,muted)
    label(s,820,497,98,22,f"{num:02d}   /   03",12,muted,True,"right")
    return s


def money(x):
    return f"{x:+,.2f}" if x else "0.00"


def capital(pres, p, info):
    title = ("首日盘前，资金全部为现金" if info["opening"] else
             "周内资金与盈亏" if info.get("weekly") else "盘后资金与盈亏")
    s = page(pres,p,1,title,True)
    label(s,42,141,330,25,"组合净权益  /  元",15,FAINT)
    label(s,40,166,380,70,f"{p['equity']:,.2f}",44,WHITE,True)
    headline = ("本周净盈亏",info["week_pnl"]) if info.get("weekly") else ("当日净盈亏",p["day_pnl"])
    for x,(key,val) in zip([440,616,792],[headline,("累计净盈亏",p["net_pnl"]),("累计成本",p["fees"])]):
        label(s,x,148,140,24,key,14,FAINT)
        fit(s,x,178,129,41,money(val) if key!="累计成本" else f"{val:,.2f}",23,color=WHITE,strong=True)
    label(s,42,249,350,31,"各市场权益占比",17,WHITE,True)
    label(s,406,249,512,31,f"股票仓位  {p['held']/p['equity']:.2%}     /     累计成交  {p['trade_count']} 笔",15,FAINT,False,"right")
    left = 42
    for i,(m,c) in enumerate(zip(p["markets"],[MINT, BLUE, GOLD])):
        n = m["equity"]/p["equity"]
        if n > 0:
            box(s,left,291,max(.15,876*n),18,c)
            left += 876*n
        x=42+i*301
        box(s,x,335,10,10,c)
        title = m["name"] + (" · 暂停" if m.get("paused") else "")
        label(s,x+21,323,250,30,f"{title}    {n:.2%}",16,WHITE,True)
        label(s,x+21,352,260,25,f"{m['equity']:,.2f} 元    ·    盈亏 {money(m['net_pnl'])}",13,FAINT)
    box(s,42,408,876,52,"16464A")
    cash_label = "现金含预留" if any(m.get("paused") for m in p["markets"]) else "可用现金"
    note = (f"{cash_label}  {p['available']:,.2f}     /     股票市值  {p['held']:,.2f}     /     "
            f"已计权益的待交收款  {p['pending_value']:,.2f}")
    if p.get("stale"):
        note += "     ·     部分待核"
    fit(s,58,414,844,39,note,15,color=MINT,strong=True)


def opening(pres, p, info):
    s = page(pres,p,2,"只有立讯精密达到首日买入门槛")
    label(s,42,133,560,26,"各市场排名第一的信号   /   模型预测上涨概率",14,MUTED)
    x0, unit = 178, 316
    cut=x0+unit*.50
    box(s,cut,193,1.5,174,INK)
    label(s,cut-65,163,130,25,"门槛 50%",13,INK,True,"center")
    for i,m in enumerate(p["markets"]):
        y=204+i*61
        name,prob=info["leaders"][i]
        label(s,42,y-6,130,25,name,16,INK,True)
        label(s,42,y+17,122,21,m["name"],11,MUTED)
        box(s,x0,y+5,unit,17,"DBE5E2")
        box(s,x0,y+5,unit*prob,17,GREEN if prob>.5 else "89AAA9")
        box(s,cut,y+2,1.5,23,INK)
        label(s,508,y-5,83,34,f"{prob:.2%}",17,GREEN if prob>.50 else MUTED,True,"right")
    box(s,620,138,298,247,NAVY)
    label(s,641,158,259,22,"模拟预案    /    尚未成交",14,MINT,True)
    order=info["order"]
    label(s,641,194,260,34,"立讯精密   "+order["code"],19,WHITE,True)
    label(s,641,237,260,29,f"拟买 {order['qty']} 股    限价 {order['limit']:.2f} 元",16,WHITE)
    box(s,641,281,255,1,"386367")
    label(s,641,297,255,29,f"含费预算 {info['budget']:,.2f} 元",18,WHITE,True)
    label(s,641,334,255,22,f"占组合权益 {info['budget']/p['equity']:.2%}",14,FAINT)
    alt=p["sensitivity"]["alternatives"]["688981.SS"]
    label(s,42,401,876,27,f"仅将中芯国际近三日涨跌幅换成训练均值，立讯精密的预测降至 {alt:.2%}。",16,GREEN,True)
    label(s,42,439,876,24,"这项检验显示模型对输入的敏感度。两地预测时段不同，分别在各市场内筛选。",13,MUTED)


def short(text):
    first = re.split(r"。", text)[0]
    if width(first)<=49:
        return first
    return re.split("，|；",first)[0]


def reason_lines(text, size):
    """Prefer whole sentences, keeping codes, dates and percentages together."""
    limit = 684 * .95 / size
    lines = []
    current = ""
    for sentence in re.split(r"(?<=。)", text):
        if current and width(current + sentence) > limit:
            lines.append(current)
            current = ""
        for token in re.findall(r"[A-Za-z0-9.%+-]+[，。、）]?|.[，。、）]?", sentence):
            if current and width(current + token) > limit:
                lines.append(current)
                current = ""
            current += token
    if current:
        lines.append(current)
    return lines


def trade_layout(trades):
    # One opening auction per mainland account, plus at most two HK sides.
    for size in (16, 15, 14, 13, 12):
        rows = [reason_lines(t.get("reason") or t["brief"], size) for t in trades]
        total = sum(26 + len(lines) * (size+4) for lines in rows)
        spare = 313 - total
        if spare >= 5 * (len(rows)-1):
            return rows, size, min(22, spare / max(1,len(rows)-1))
    raise ValueError("逐笔说明超出本页可读范围")


def actions(pres,p,info):
    trades = p["trades"]
    title = f"今日成交 {len(trades)} 笔，逐笔复核买卖理由" if trades else "今日没有已确认成交"
    s = page(pres,p,2,title)
    if trades:
        rows, size, gap = trade_layout(trades)
        y=131
        for t, lines in zip(trades, rows, strict=True):
            buy=t["side"]=="买入"
            height=26+len(lines)*(size+4)
            box(s,42,y,5,height,GREEN if buy else "BC6B29")
            label(s,60,y-2,168,25,t["side"]+"  "+t["name"],16,INK,True)
            label(s,60,y+24,168,22,t["code"]+"   "+t["auction"],12,MUTED)
            price = f"{t['price']:.3f} 港元" if t["currency"]=="HKD" else f"{t['price']:.2f} 元"
            label(s,234,y-2,240,25,f"{t['qty']} 股  ×  {price}",15,INK,True)
            note=(f"占上期权益 {t['weight']:.2%}" if buy else f"配对盈亏 {money(t['pnl'])}")
            fit(s,478,y-2,440,25,f"费用 {t['fees']:,.2f} 元    /    {note}",14,color=MUTED,align="right")
            for j,line in enumerate(lines):
                label(s,234,y+25+j*(size+4),684,size+4,line,size,GREEN)
            y += height+gap
        if len(trades) <= 2 and y <= 340:
            top=max(306,y)
            box(s,42,top,876,1,RULE)
            for i,m in enumerate(p["markets"]):
                label(s,42,top+7+32*i,108,25,m["name"]+"计划",14,MUTED,True)
                fit(s,161,top+7+32*i,755,25,short(m["plan"]),15,color=INK)
        note = f"港股通待确认利润 {p['deferred']:,.2f} 元，交收后再计入。" if p["deferred"] else "配对净盈亏已计入买卖两侧的交易费用。"
    else:
        for i,m in enumerate(p["markets"]):
            y=148+96*i
            box(s,42,y,6,65,GREEN)
            label(s,62,y+10,120,39,m["name"],20,INK,True)
            fit(s,188,y-3,730,32,short(m["reason"]),17,color=INK,strong=True)
            fit(s,188,y+32,730,32,"计划   /   "+short(m["plan"]),15,color=MUTED)
        note = "未成交计划不占用仓位。未能核实的交易不补记。"
    label(s,42,451,876,24,note,13,MUTED)


def process(pres,p,info):
    policy=info.get("policy") or {}
    review=policy.get("review",{})
    s=page(pres,p,3,"遇到异常时暂停新买入，保留卖出计划")
    for i,(tag,sub,body,detail) in enumerate([
        ("01","逐笔复盘","近 20 天","分市场看已确认的配对交易"),
        ("02","调整门槛","50% → 52%","至少 5 笔且平均净收益率 ≤ 0"),
        ("03","风险检查","暂缓买入","公告异常或无法核验的个股")]):
        x=42+i*304
        box(s,x,150,267,144,NAVY if i==1 else PALE)
        label(s,x+16,163,230,24,tag+"    /    "+sub,14,MINT if i==1 else GREEN,True)
        label(s,x+16,193,235,51,body,27,WHITE if i==1 else INK,True)
        fit(s,x+16,249,235,24,detail,14,color=FAINT if i==1 else INK)
        if i<2:
            box(s,x+276,214,19,15,GREEN,MSO_SHAPE.RIGHT_ARROW)
    values=[]
    for m in p["markets"]:
        if m.get("paused"):
            values.append(f"{m['name']}  暂停交易")
            continue
        r=review.get(m["name"],dict(n=0,threshold=.5))
        values.append(f"{m['name']}  {r['n']} 笔  ·  须高于 {r['threshold']:.0%}")
    label(s,42,308,876,27,"已确认的交易笔数与开仓门槛",15,MUTED)
    fit(s,42,337,876,31,"     /     ".join(values),17,color=INK,strong=True)
    if info["opening"]:
        line="18:42 查沪深与北交所公告，18:45 复盘，19:00 发布。首日盘前计划保持不变。"
    elif not policy.get("trading_day"):
        line="休市时保留既有计划，不补记交易。" if policy else "本期未提供复盘数据。"
    else:
        codes="、".join(dict.fromkeys(x["code"] for x in policy["events"]))
        count=policy.get("announcement_count", 11)
        line=f"已核 {len(policy['checked'])} / {count} 只境内股票的公告标题。"
        if codes:
            line += f"发现 {len(set(codes.split('、')))} 只风险样本，详见日报中的公告链接。"
        elif len(policy["checked"]) < count:
            line += "无法核验的标的暂缓新买入。"
        else:
            line += "已核范围内未命中明确风险标题。"
        if policy["shock"]:
            line=f"沪深样本有 {policy['fallen']} 只跌幅达到 3%，本轮暂停所有新买入。"
    blocked=[r["code"] for k,r in policy.get("actions",{}).items() if k!="own" and r["blocked"]]
    fit(s,42,380,876,35,line,15,color=GREEN,strong=True)
    detail=("本轮暂缓 "+"、".join(blocked)+"。详见当日风险记录。" if blocked else
            "沪深 9 只样本中若至少 6 只跌幅达到 3%，本轮暂停各市场新买入。")
    fit(s,42,420,876,26,detail,14,color=MUTED)
    label(s,42,449,876,24,"港股通另核交易资格与额度。卖出仍须满足各市场规则，缺少证据不记成交。",13,MUTED)


def render(info):
    p = info["portfolio"]
    pres = Presentation()
    pres.slide_width, pres.slide_height = Pt(960), Pt(540)
    prop=pres.core_properties
    prop.author=prop.last_modified_by="RSI Invest"
    prop.title=p["day"]+" · 中国股票模拟交易"
    prop.comments=""
    prop.created=prop.modified=datetime.fromisoformat(p["day"])
    capital(pres,p,info)
    (opening if info["opening"] else actions)(pres,p,info)
    process(pres,p,info)
    raw=io.BytesIO()
    pres.save(raw)
    out=io.BytesIO()
    with ZipFile(raw) as src, ZipFile(out,"w",compression=ZIP_DEFLATED) as target:
        for name in sorted(src.namelist()):
            # Drop the stock template's blank preview and opaque printer settings.
            if name.endswith((".bin", ".jpeg")):
                continue
            data=src.read(name)
            if name in ("_rels/.rels","ppt/_rels/presentation.xml.rels","[Content_Types].xml"):
                xml = etree.fromstring(data)
                for item in list(xml):
                    if (item.get("Target","").endswith((".bin",".jpeg"))
                            or item.get("Extension") in ("bin","jpeg")):
                        xml.remove(item)
                data=etree.tostring(xml, encoding="UTF-8", xml_declaration=True)
            if name=="docProps/app.xml":
                data=(b'<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
                      b'<Application>RSI Invest</Application><PresentationFormat>16:9</PresentationFormat>'
                      b'<Slides>3</Slides></Properties>')
            if name=="ppt/presentation.xml":
                data=data.replace(b'type="screen4x3"',b'type="screen16x9"')
            stamp=datetime.fromisoformat(p["day"]).timetuple()[:6]
            target.writestr(ZipInfo(name,stamp),data,compress_type=ZIP_DEFLATED)
    return out.getvalue()


if __name__ == "__main__":
    sys.stdout.buffer.write(render(json.load(sys.stdin)))
