"""Versioned supplier billing schedules. Only private database records contain rates."""
import hashlib
import json
import io
import re
import zipfile
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from html import escape
from collections import defaultdict
from openpyxl import load_workbook

KEYS = ["中标物流商","中标份额","大区","国家","线路名称","起始点","目的点"]
BASE = "卡车拖车费"

def clean(v):
    return "" if v is None else str(v).strip()

def amount(v):
    if v is None or clean(v) in {"","-","—","–","/"}:
        return None
    try:
        n=Decimal(clean(v).replace(",",""))
    except InvalidOperation:
        return None
    return n if n.is_finite() and n>=0 else None

def share(v):
    if clean(v)=="备选":
        return "备选"
    s=clean(v)
    n=amount(s.rstrip("%"))
    if n is None:
        raise ValueError("中标份额缺失或无法识别")
    n=n/100 if s.endswith("%") else n
    if n>1:
        raise ValueError("中标份额应为百分数或 0 至 1 的小数")
    return format((n*100).normalize(),"f")+"%"

def parse(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if sum(i.file_size for i in archive.infolist())>50000000:
            raise ValueError("解压后的工作簿过大")
    wb=load_workbook(io.BytesIO(raw),data_only=False,keep_links=False)
    if len(wb.worksheets)!=1:
        raise ValueError("请单独上传一个中标汇总工作表，避免遗漏其他表的报价。")
    ws=wb.worksheets[0]
    if ws.max_row>10001 or ws.max_column>150:
        raise ValueError("工作表超出导入范围")
    cols=[clean(c.value) for c in ws[1]]
    names=[c for c in cols if c]
    if len(names)!=len(set(names)) or not set(KEYS+[BASE]).issubset(names):
        raise ValueError("请检查重复表头或缺少的字段（中标物流商、中标份额、大区、国家、线路名称、起始点、目的点、卡车拖车费）。")
    fees=[k for k in names if k not in KEYS+["备注"]]
    notes={}
    for area in ws.merged_cells.ranges:
        if cols[area.min_col-1]=="备注" and area.min_col==area.max_col:
            val=clean(ws.cell(area.min_row,area.min_col).value)
            for row in range(area.min_row,area.max_row+1):
                if ws.cell(row,cols.index(KEYS[0])+1).value!=ws.cell(area.min_row,cols.index(KEYS[0])+1).value:
                    raise ValueError(f"备注范围 {area} 跨供应商，请拆分核对。")
                notes[row]=val
    grouped=defaultdict(list)
    seen=set()
    for i,cells in enumerate(ws.iter_rows(min_row=2),2):
        if not any(clean(c.value) for c in cells):
            continue
        if any(c.data_type in ("f","e") for c in cells):
            raise ValueError(f"第 {i} 行有公式或错误，请核实后粘贴为值。")
        if any(not k and clean(c.value) for k,c in zip(cols,cells)):
            raise ValueError(f"第 {i} 行有无表头数据。")
        row={k:clean(c.value) for k,c in zip(cols,cells) if k}
        if any(not row[k] for k in KEYS) or amount(row[BASE]) is None:
            raise ValueError(f"第 {i} 行缺少线路、供应商、份额或有效卡车拖车费。")
        key=tuple(row[k] for k in KEYS if k!="中标份额")
        if key in seen:
            raise ValueError(f"第 {i} 行供应商线路重复，请核对报价。")
        seen.add(key)
        try:
            row["中标份额"]=share(row["中标份额"])
        except ValueError as e:
            raise ValueError(f"第 {i} 行 {e}") from e
        row["备注"]=notes.get(i,row.get("备注",""))
        row["原表行"]=i
        grouped[row["中标物流商"]].append(row)
    if not grouped:
        raise ValueError("没有有效报价。")
    return [{"supplier":k,"sheet":ws.title,"fees":fees,"rows":rows} for k,rows in grouped.items()]

def draft(group,source,start="",end="",currency=""):
    if bool(start)!=bool(end) or (start and start>end):
        raise ValueError("请同时填写起止日并核对顺序，或均留空。")
    data=dict(group,start=str(start or ""),end=str(end or ""),currency=currency)
    serial=json.dumps(data,ensure_ascii=False,sort_keys=True)
    return dict(data,source=source,number="DR-"+hashlib.sha256(serial.encode()).hexdigest()[:16].upper())

def init(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS gtms_supplier_billing_drafts(
        contract_no TEXT PRIMARY KEY, supplier TEXT NOT NULL, content_json TEXT NOT NULL,
        created_utc TEXT NOT NULL, created_by TEXT NOT NULL)""")

def save(conn,items,actor):
    init(conn)
    n=0
    for d in items:
        cur=conn.execute("""INSERT INTO gtms_supplier_billing_drafts
          (contract_no,supplier,content_json,created_utc,created_by)
          VALUES (?,?,?,?,?) ON CONFLICT(contract_no) DO NOTHING""",
          (d["number"],d["supplier"],json.dumps(d,ensure_ascii=False),datetime.now(timezone.utc).isoformat(),actor))
        n+=cur.rowcount
    return n

def period(d):
    return d["start"]+" 至 "+d["end"] if d["start"] else "待确认"

def summary(d):
    rows=d["rows"]
    return {"合同编号":d["number"],"中标物流商":d["supplier"],"线路报价":len(rows),
            "备选":sum(r["中标份额"]=="备选" for r in rows),"币种":d["currency"] or "待确认",
            "有效期":period(d),"状态":"草案"}

def printable(d):
    e=lambda v:escape(str(v))
    h=['''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>供应商计费合同草案</title>
<style>body{font:15px/1.55 system-ui,sans-serif;color:#18344c;max-width:1100px;margin:auto;padding:30px}
h1{font-size:26px}h2{font-size:19px}header{border-top:5px solid #176974;padding-top:14px}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{padding:6px;text-align:left;border-bottom:1px solid #d4e0e4;overflow-wrap:anywhere}
th{background:#e6f4f3}small{color:#526779}p{white-space:pre-wrap}b{color:#a35215}
section{margin-top:32px}tr{break-inside:avoid}@page{size:A4 landscape;margin:13mm}
@media print{body{padding:0;font-size:12px}section{break-before:page}table{font-size:11px}td,th{padding:4px}thead{display:table-header-group}}</style><body>''']
    def header():
        return f'<header>美国港后拖车　/　{e(d["number"])}　　<b>草案 · 未启用</b><h1>{e(d["supplier"])}</h1></header>'
    h.extend([header(),'<h2>供应商计费合同　/　线路与中标份额</h2>',
       f'<p>有效期　{e(period(d))}　　 币种　{e(d["currency"] or "待确认")}　　 计费单位及适用条件按原合同核实</p>',
       f'<small>来源　{e(d["source"])}　{e(d["sheet"])}　共 {len(d["rows"])} 条报价</small>',
       '<p>备选线路单列标识，不分配默认份额。0 为原表零报价，横线或空白均不按零元结算。附加费按适用条件单独核对，不自动累加。</p>'])
    def table(keys,rows):
        h.append('<table><thead><tr>'+''.join('<th>'+e(k)+'</th>' for k in keys)+'</tr></thead><tbody>')
        for r in rows:
            h.append('<tr>'+''.join('<td>'+e(r[k] if r[k]!="" else "空白")+'</td>' for k in keys)+'</tr>')
        h.append('</tbody></table>')
    table(["原表行","大区","国家","线路名称","起始点","目的点","中标份额",BASE],d["rows"])
    for note in dict.fromkeys(r["备注"] for r in d["rows"] if r["备注"]):
        ids='、'.join(str(r["原表行"]) for r in d["rows"] if r["备注"]==note)
        h.append(f'<p><b>原表第 {ids} 行备注</b><br>{e(note)}</p>')
    extras=[k for k in d["fees"] if k!=BASE]
    for i in range(0,len(extras),7):
        h.extend(['<section>',header(),'<h2>附加费报价　/　按原表行号对应线路</h2>'])
        table(["原表行","目的点"]+extras[i:i+7],d["rows"])
        h.append('</section>')
    return ''.join(h)+'</body></html>'

def bundle(items):
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w",zipfile.ZIP_DEFLATED) as z:
        for d in items:
            name=re.sub(r'[^\w .-]',"_",d["supplier"])[:65]
            z.writestr(d["number"]+"_"+name+".html",printable(d))
    return stream.getvalue()

LANE_VIEW_VERSION = 2

def lanes_for(docs):
    """Keep source names distinct even when endpoints match."""
    lanes=defaultdict(lambda:defaultdict(list))
    for d in docs:
        for row in d["rows"]:
            lane=tuple(clean(row.get(k)) for k in ("国家","起始点","目的点","线路名称"))
            lanes[lane][d["supplier"]].append((d,row))
    return lanes

def fee_matrix(pairs):
    fees=list(dict.fromkeys([BASE]+[k for d,r in pairs for k in d["fees"]]))
    rows=[]
    for k in fees:
        line={"费用项目":k}
        for d,r in pairs:
            line[d["supplier"]]=("未列项" if k not in d["fees"] else clean(r.get(k)) or "空白")
        rows.append(line)
    return rows

def legacy_docs(conn):
    from contract_rates import _init
    _init(conn)
    result=[]
    for rec in conn.execute("SELECT * FROM gtms_postport_contract_rates WHERE enabled=1 ORDER BY supplier_name,lane_name").fetchall():
        x=dict(rec)
        row=dict(zip(KEYS,[x[k] for k in ("supplier_name","bid_share","region","country","lane_name","origin","destination")]))
        try:
            row["中标份额"]=share(row["中标份额"])
        except ValueError:
            pass
        extras=json.loads(x["charges_json"])
        row.update(extras)
        row.update({BASE:x["base_rate"],"备注":x["remark"],"原表行":"未记录"})
        result.append(dict(supplier=x["supplier_name"],rows=[row],fees=[BASE]+list(extras),
            number=x["rate_key"][:12],currency="",start=x["effective_from"],end=x["effective_to"],
            source=x["source_file"],sheet="原线路报价",created=x["imported_at"]))
    return result

def lane_view(docs,scope):
    import streamlit as st
    import pandas as pd
    lanes=lanes_for(docs)
    if not lanes:
        st.info("暂无线路。可上传中标表预览，或在供应商合同中生成草案。")
        return
    key="price_"+scope
    a,b,c=st.columns([1,2,1])
    origin=a.selectbox("起始点",["全部"]+sorted({k[1] for k in lanes}),key=key+"_origin")
    search=b.text_input("线路或目的仓",placeholder="输入仓名、邮编或线路关键词",key=key+"_search").strip().casefold()
    include=c.checkbox("包含备选供应商",value=True,key=key+"_backup")
    matches=[k for k in lanes if (origin=="全部" or k[1]==origin) and search in " ".join(k).casefold()]
    if not matches:
        st.info("没有匹配线路，请调整起始点或关键词。")
        return
    lane=st.selectbox(f"选择线路（{len(matches)} 条）",sorted(matches),
        format_func=lambda k:f"{k[3]}  ·  {len(lanes[k])} 家",key=key+"_lane")
    st.caption(f"{lane[0]}　{lane[1]} → {lane[2]}")
    siblings=[k[3] for k in lanes if k!=lane and k[:3]==lane[:3]]
    if siblings:
        st.warning("相同起止点另有不同线路名称，请核对原表及备注。另列线路为 "+"、".join(siblings))
    group=lanes[lane]
    chosen=[]
    if any(len(v)>1 for v in group.values()):
        st.caption("同一供应商存在多份报价。默认展示该线路最近保存的版本，可逐家切换，日期不代表已启用。")
    for vendor,versions in sorted(group.items()):
        idx=0
        if len(versions)>1:
            suffix=hashlib.sha256(repr((lane,vendor)).encode()).hexdigest()[:16]
            def label(i):
                d,r=versions[i]
                return f'{d.get("created","")[:10]} 保存 / {period(d)} / {d["number"]} / 行 {r["原表行"]}'
            idx=st.selectbox(vendor+" 合同版本",list(range(len(versions))),format_func=label,key=key+suffix)
        d,r=versions[idx]
        if include or r.get("中标份额")!="备选":
            chosen.append((d,r))
    if not chosen:
        st.info("该线路仅有备选报价，请勾选「包含备选供应商」。")
        return
    chosen.sort(key=lambda p:p[1]["中标份额"]=="备选")
    matrix=fee_matrix(chosen)
    st.subheader("供应商报价对比")
    if len({d["currency"] for d,r in chosen})>1 or any(not d["currency"] for d,r in chosen):
        st.caption("币种未确认或不一致，请按合同核实。以下展示原始报价，未做汇率换算。")
    info=[{"供应商":d["supplier"],"中标份额":r["中标份额"],BASE:clean(r[BASE]) or "空白",
           "币种":d["currency"] or "待确认","有效期":period(d),"报价编号":d["number"],
           "来源":d["source"],"原表行":str(r["原表行"])} for d,r in chosen]
    st.dataframe(pd.DataFrame(info),hide_index=True,use_container_width=True)
    st.caption(f"{len(chosen)} 家供应商，{len(matrix)} 项费用。0 表示零报价，横线、空白和未列项均不折算为零。附加费按适用条件核对。")
    st.markdown(comparison_table(chosen,matrix),unsafe_allow_html=True)
    for d,r in chosen:
        if r.get("备注"):
            with st.expander(d["supplier"]+" 报价备注",expanded=True):
                st.text(r["备注"])
    st.download_button("下载该线路比价表（可打印）",lane_html(lane,chosen).encode("utf-8"),
                       "lane-compare.html","text/html",key=key+"_download")

def comparison_table(pairs,matrix):
    e=lambda x:escape(str(x))
    html=['<div style="max-height:560px;overflow:auto;border:1px solid #d7e1eb;border-radius:12px;background:white;color:#163151"><table style="width:100%;border-collapse:separate;border-spacing:0;font-size:14px"><thead><tr>']
    for title in ["费用项目"]+[d["supplier"] for d,r in pairs]:
        html.append('<th style="position:sticky;top:0;z-index:2;background:#193956;color:white;min-width:155px;padding:12px;text-align:left;overflow-wrap:anywhere">'+e(title)+'</th>')
    html.append('</tr></thead><tbody>')
    for i,row in enumerate(matrix):
        bg="#d9f2ec" if not i else ("#f2f6fa" if i%2 else "#fff")
        html.append('<tr>')
        for j,v in enumerate([row["费用项目"]]+[row[d["supplier"]] for d,r in pairs]):
            style="position:sticky;left:0;" if j==0 else ""
            html.append(f'<td style="{style}background:{bg};padding:9px 12px;text-align:{"right" if j else "left"};font-weight:{650 if i==0 or j==0 else 400}">{e(v)}</td>')
        html.append('</tr>')
    return ''.join(html)+'</tbody></table></div>'

def lane_html(lane,pairs):
    e=lambda x:escape(str(x))
    h=['<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>线路报价对比</title><style>body{font:15px/1.6 system-ui;color:#193956;margin:3%}p{white-space:pre-wrap}@media print{div{max-height:none!important;overflow:visible!important}td,th{position:static!important;min-width:0!important;padding:4px!important;font-size:11px}th{color:#193956!important}tr{break-inside:avoid}@page{size:A4 landscape}}</style><body>',
       '<h1>'+e(lane[3])+'</h1><p>'+e(lane[0])+'　'+e(lane[1])+' → '+e(lane[2])+'</p>']
    for d,r in pairs:
        h.append('<p><strong>'+e(d["supplier"])+'</strong>　'+e(r["中标份额"])+'　'+e(d["currency"] or "币种待确认")+'　有效期 '+e(period(d))+'　'+e(d["number"])+'　'+e(d["source"])+' 第 '+e(r["原表行"])+' 行</p>')
    h.append('<p>仅供核价。横线、空白和未列项不作零报价处理。</p>')
    h.append(comparison_table(pairs,fee_matrix(pairs)).replace("max-height:560px","max-height:none"))
    for d,r in pairs:
        if r.get("备注"):
            h.append('<p><strong>'+e(d["supplier"])+'</strong><br>'+e(r["备注"])+'</p>')
    return ''.join(h)+'</body></html>'


PRICE_STYLE = """<style>
.vp-sheet{background:white;color:#142e43;padding:clamp(12px,2vw,32px);border:1px solid #dbe3ea;border-top:5px solid #153752;font:14px/1.55 system-ui,sans-serif;overflow-wrap:anywhere}
.vp-sheet .vp-top{display:flex;justify-content:space-between;flex-wrap:wrap;color:#536b80;gap:8px;font-size:13px}
.vp-sheet .vp-name{font-size:clamp(18px,2vw,26px);font-weight:700;margin:14px 0}
.vp-sheet .vp-meta{display:flex;flex-wrap:wrap;gap:10px 28px;background:#eef4f7;padding:13px}
.vp-sheet .vp-head{font-size:17px;font-weight:700;margin:24px 0 8px}
.vp-sheet .vp-scroll{overflow:auto;max-height:560px}
.vp-sheet table{border-collapse:separate;border-spacing:0;width:100%;font-size:13px;font-variant-numeric:tabular-nums}
.vp-sheet th,.vp-sheet td{padding:9px 11px;border:0;border-bottom:1px solid #dce5eb;min-width:76px;text-align:right}
.vp-sheet th{position:sticky;top:0;z-index:2;background:#183c58;color:white;font-weight:600}
.vp-sheet td{background:white;color:#142e43}
.vp-sheet tr:nth-child(even) td{background:#f5f8fb}
.vp-sheet tr:hover td{background:#e3f1f1}
.vp-sheet tr>:first-child{position:sticky;left:0;text-align:left;min-width:210px;z-index:1}
.vp-sheet th:first-child{z-index:3}
.vp-sheet tr>td.vp-base{background:#e4f5f1;color:#106658;font-weight:700}
.vp-sheet .vp-muted{font-size:12px;color:#526b7c;margin:10px 0}
.vp-sheet .vp-note{white-space:pre-wrap;border-left:3px solid #cc9250;padding:8px 14px;background:#fff9ef;margin:8px 0}
@media print{.vp-sheet{border:0;padding:0}.vp-sheet .vp-scroll{overflow:visible;max-height:none}
.vp-sheet .vp-group{break-before:page}.vp-sheet tr{break-inside:avoid}
.vp-sheet tr>*:first-child{min-width:0;width:26%;position:static}
.vp-sheet th,.vp-sheet td{min-width:0;font-size:11px;position:static;color:#142e43;padding:5px}
.vp-sheet th{border-top:2px solid #183c58}.vp-sheet table{table-layout:fixed}
.vp-tools{display:none}@page{size:A4 landscape;margin:12mm}}
</style>"""

def price_sheet(doc,scope="saved"):
    e=lambda val:escape(clean(val))
    rows=doc["rows"]
    status={"saved":"合同草案 · 未启用","preview":"中标表预览 · 未启用","legacy":"原线路报价 · 已启用"}[scope]
    validity=(doc["start"] or "待确认")+" 至 "+(doc["end"] or "待确认") if doc["start"] or doc["end"] else "待确认"
    parts=['<article class="vp-sheet">',
           f'<div class="vp-top"><strong>港后拖车服务　/　合同价格表</strong><span>{status}　{e(doc["number"])}</span></div>',
           f'<div class="vp-name">{e(doc["supplier"])}</div>',
           f'<div class="vp-meta"><span>有效期　{e(validity)}</span><span>币种　{e(doc["currency"] or "待确认")}</span><span>线路报价　{len(rows)} 条</span><span>其中备选　{sum(r["中标份额"]=="备选" for r in rows)} 条</span></div>',
           f'<div class="vp-muted">来源　{e(doc["source"])}　{e(doc["sheet"])}</div>',
           '<div class="vp-head">线路与基础运价</div>']
    def table(keys):
        parts.append('<div class="vp-scroll"><table><thead><tr>'+''.join('<th>'+e(k)+'</th>' for k in keys)+'</tr></thead><tbody>')
        for row in rows:
            parts.append('<tr>')
            for k in keys:
                value=e(row[k]) if k in row else "未列项"
                attr=' class="vp-base"' if k==BASE else ''
                parts.append('<td'+attr+'>'+(value or "空白")+'</td>')
            parts.append('</tr>')
        parts.append('</tbody></table></div>')
    table(["线路名称","原表行","国家","大区","起始点","目的点","中标份额",BASE])
    parts.append('<div class="vp-muted">0 为零报价。横线、空白及未列项均不按零元计费。附加费依合同条件核对，未计入基础运价。</div>')
    extras=[k for k in doc["fees"] if k!=BASE]
    for i in range(0,len(extras),7):
        block=extras[i:i+7]
        parts.append(f'<section class="vp-group"><div class="vp-head">附加费明细　{i+1}–{i+len(block)} / {len(extras)}</div><div class="vp-muted">{e(doc["supplier"])}　{e(doc["number"])}　{e(doc["currency"] or "币种待确认")}</div>')
        table(["线路名称","原表行"]+block)
        parts.append('</section>')
    notes=defaultdict(list)
    for r in rows:
        if r.get("备注"):
            notes[r["备注"]].append(str(r["原表行"]))
    if notes:
        parts.append('<div class="vp-head">原表计费备注</div>')
        for note,ids in notes.items():
            parts.append('<div class="vp-note"><strong>原表行　'+e("、".join(ids))+'</strong><br>'+e(note)+'</div>')
    return ''.join(parts)+'</article>'

def price_page(doc,scope):
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>合同价格表</title>'
            +PRICE_STYLE+'<body>'+price_sheet(doc,scope)+'</body></html>')

def price_view(docs,scope):
    import streamlit as st
    if not docs:
        st.info("该来源没有价格记录。请选择其他来源，或请管理员上传中标表。")
        return
    prefix="price_catalog_"+scope
    a,b=st.columns([2,3])
    supplier=a.selectbox("供应商",sorted({d["supplier"] for d in docs}),key=prefix+"_supplier")
    versions=[d for d in docs if d["supplier"]==supplier]
    def label(i):
        d=versions[i]
        name=d["rows"][0]["线路名称"] if scope=="legacy" else d.get("created","")[:10]
        return f'{name}　{period(d)}　{d["number"]}'
    selected=b.selectbox("线路报价" if scope=="legacy" else "合同版本",list(range(len(versions))),format_func=label,key=prefix+"_version_"+supplier)
    doc=versions[selected]
    origins=sorted({r["起始点"] for r in doc["rows"]})
    a,b=st.columns([1,2])
    origin=a.selectbox("起始点",["全部"]+origins,key=prefix+"_origin_"+doc["number"])
    keyword=b.text_input("筛选线路或目的仓",key=prefix+"_query_"+doc["number"]).strip().casefold()
    rows=[r for r in doc["rows"] if (origin=="全部" or r["起始点"]==origin)
          and keyword in (r["线路名称"]+" "+r["目的点"]).casefold()]
    if not rows:
        st.info("没有匹配的线路，请调整筛选条件。")
        return
    selected_doc=dict(doc,rows=rows)
    if len(rows)!=len(doc["rows"]):
        st.caption(f'当前显示 {len(rows)} / {len(doc["rows"])} 条报价，下载内容与筛选结果一致。')
    st.download_button("下载当前价格表（浏览器打印）",price_page(selected_doc,scope).encode("utf-8"),
                       "prices-"+doc["number"]+".html","text/html",key=prefix+"_print")
    st.html(PRICE_STYLE+price_sheet(selected_doc,scope))


def show_billing(user,db):
    import streamlit as st
    import pandas as pd
    from auth import is_admin
    from db_backend import connect
    from contract_rates import show_contract_rates
    st.title("供应商计费合同管理")
    view=st.radio("管理内容",["按线路比价","合同价格表","供应商合同","原线路报价维护"],horizontal=True,label_visibility="collapsed",key="billing_section")
    if view=="原线路报价维护":
        show_contract_rates(user,db)
        return
    with connect(db) as conn:
        init(conn)
        stored=[dict(r) for r in conn.execute("SELECT * FROM gtms_supplier_billing_drafts ORDER BY created_utc DESC, supplier").fetchall()]
    if view in ("按线路比价","合同价格表"):
        display_quotes=price_view if view=="合同价格表" else lane_view
        options=["已保存的合同草案","原线路报价（已启用）"]
        if is_admin(user):
            options.append("中标表预览")
        source=st.radio("报价来源",options,index=0 if stored or len(options)==2 else 2,horizontal=True,key="bc_source")
        if source==options[0]:
            docs=[dict(json.loads(r["content_json"]),created=r["created_utc"]) for r in stored]
            display_quotes(docs,"saved")
        elif source==options[1]:
            with connect(db) as conn:
                docs=legacy_docs(conn)
            display_quotes(docs,"legacy")
        elif is_admin(user):
            upload=st.file_uploader("上传中标汇总表，直接按线路预览报价",type=["xlsx"],key="bc_preview")
            if upload:
                try:
                    groups=parse(upload.getvalue())
                except Exception as exc:
                    st.error(str(exc) if isinstance(exc,ValueError) else "无法读取中标表，请检查文件格式。")
                    return
                docs=[draft(g,upload.name) for g in groups]
                if st.button("保存本批供应商合同草案",key="bc_save_preview"):
                    with connect(db) as conn:
                        created=save(conn,docs,user.get("username",""))
                    st.success(f"已新增 {created} 份草案，跳过 {len(docs)-created} 份相同草案。请切换到已保存的合同草案查看。")
                st.caption("从预览保存时，币种和有效期待确认。如需指定，请在供应商合同中生成。")
                display_quotes(docs,"preview")
        return
    if is_admin(user):
        with st.expander("从中标结果生成计费合同",expanded=not stored):
            upload=st.file_uploader("上传美国港后拖车中标结果（单工作表）",type=["xlsx"],key="billing_upload")
            if upload:
                try:
                    raw=upload.getvalue()
                    groups=parse(raw)
                except Exception as exc:
                    st.error(str(exc) if isinstance(exc,ValueError) else "无法读取该工作簿，请检查 XLSX 文件。")
                    return
                token=hashlib.sha256(raw).hexdigest()[:16]
                a,b,c=st.columns(3)
                start=a.date_input("生效日",value=None,key="bc_start"+token)
                end=b.date_input("截止日",value=None,key="bc_end"+token)
                currency=c.selectbox("计费币种",["","USD","CNY","CAD","EUR","GBP","AUD"],format_func=lambda v:v or "待确认",key="bc_cur"+token)
                try:
                    docs=[draft(g,upload.name,start,end,currency) for g in groups]
                except ValueError as exc:
                    st.warning(str(exc))
                    return
                flat=[r for d in docs for r in d["rows"]]
                st.caption(f'{len(docs)} 家供应商，{len(flat)} 条线路报价，其中 {sum(r["中标份额"]=="备选" for r in flat)} 条备选。币种和日期适用于本批所有草案，未确认可留空。')
                st.dataframe(pd.DataFrame([summary(d) for d in docs]),hide_index=True,use_container_width=True)
                st.dataframe(pd.DataFrame(flat),hide_index=True,use_container_width=True,height=270)
                st.caption("相同内容自动去重。变更报价、币种或日期会新建版本，保留历史草案。保存不会启用计费或覆盖原线路报价。")
                st.download_button("下载本批合同草案 ZIP",bundle(docs),"billing-drafts.zip","application/zip")
                if st.button("生成并保存合同草案",type="primary"):
                    with connect(db) as conn:
                        created=save(conn,docs,user.get("username",""))
                    st.session_state["bc_saved"]=f"新增 {created} 份草案，跳过 {len(docs)-created} 份重复合同。"
                    st.rerun()
    if "bc_saved" in st.session_state:
        st.success(st.session_state.pop("bc_saved"))
    if not stored:
        st.info("暂无已保存的合同草案。管理员可上传中标结果批量生成。")
        return
    docs=[json.loads(r["content_json"]) for r in stored]
    a,b,c=st.columns(3)
    a.metric("供应商",len({d["supplier"] for d in docs}))
    b.metric("合同草案（含历史版本）",len(docs))
    c.metric("线路报价（含历史版本）",sum(len(d["rows"]) for d in docs))
    supplier=st.selectbox("中标物流商",["全部"]+sorted({d["supplier"] for d in docs}),key="bc_vendor")
    filtered={d["number"]:d for d in docs if supplier=="全部" or supplier==d["supplier"]}
    info={r["contract_no"]:r for r in stored}
    st.dataframe(pd.DataFrame([dict(summary(d),生成时间UTC=info[k]["created_utc"][:19],操作人=info[k]["created_by"]) for k,d in filtered.items()]),hide_index=True,use_container_width=True)
    chosen=st.selectbox("查看合同版本",list(filtered),format_func=lambda k:filtered[k]["supplier"]+" / "+k,key="bc_version")
    doc=filtered[chosen]
    st.subheader(doc["supplier"])
    st.caption(f'草案，未启用。有效期 {period(doc)}，币种 {doc["currency"] or "待确认"}。来源 {doc["source"]} / {doc["sheet"]}')
    st.download_button("下载此合同（浏览器可打印）",printable(doc).encode(),chosen+".html","text/html")
    rows=doc["rows"]
    lane=st.selectbox("线路及份额",range(len(rows)),format_func=lambda i:rows[i]["线路名称"]+" / "+rows[i]["中标份额"],key="bc_lane"+chosen)
    row=rows[lane]
    st.caption(f'原表第 {row["原表行"]} 行，{row["起始点"]} → {row["目的点"]}')
    if row["备注"]:
        st.text(row["备注"])
    st.dataframe(pd.DataFrame([{"费用项目":k,"原表报价":row[k] or "空白","核对":("数值" if amount(row[k]) is not None else "待核实")} for k in doc["fees"]]),hide_index=True,use_container_width=True,height=420)
