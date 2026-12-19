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

def show_billing(user,db):
    import streamlit as st
    import pandas as pd
    from auth import is_admin
    from db_backend import connect
    from contract_rates import show_contract_rates
    st.title("供应商计费合同管理")
    view=st.radio("管理内容",["供应商合同","原线路报价维护"],horizontal=True,label_visibility="collapsed",key="billing_section")
    if view=="原线路报价维护":
        show_contract_rates(user,db)
        return
    with connect(db) as conn:
        init(conn)
        stored=[dict(r) for r in conn.execute("SELECT * FROM gtms_supplier_billing_drafts ORDER BY created_utc DESC, supplier").fetchall()]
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
