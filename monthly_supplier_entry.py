"""Global monthly KPI workbook import: preserve every source data row for reconciliation."""
import json
import os
import sqlite3
from db_backend import connect as db_connect, read_sql, is_neon
from create_neon_schema import KPI_TABLES
from kpi_summary import summarize
import kpi_neon_queries as neon_kpi
from datetime import datetime, timezone
from io import BytesIO
import pandas as pd
import streamlit as st

DB = os.environ.get("KPI_DB_PATH", os.path.join(os.path.dirname(__file__), "supplier_kpi.db"))
SHEETS = ["港后提柜及时率", "送仓准时率", "送仓时效", "提空及时率", "还柜及时率"]
IMPORT_SHEETS = SHEETS + ["台账"]

def connect():
    conn = db_connect(DB, timeout=60)
    if not is_neon():
        conn.execute("""CREATE TABLE IF NOT EXISTS kpi_raw_rows_v2(
            month TEXT NOT NULL, metric TEXT NOT NULL, source_row INTEGER NOT NULL,
            payload TEXT NOT NULL, source_file TEXT NOT NULL, imported_at TEXT NOT NULL,
            PRIMARY KEY(month,metric,source_row))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS kpi_batches_v2(
            month TEXT PRIMARY KEY, source_file TEXT NOT NULL, imported_at TEXT NOT NULL,
            row_count INTEGER NOT NULL)""")
        conn.commit()
    return conn

def parse_month(value, chosen_month):
    if value is None or str(value).strip() == "":
        return chosen_month
    if isinstance(value, datetime):
        m = value.month
        year = value.year
    else:
        raw = str(value).strip()
        try:
            if raw.replace(".0", "").isdigit() and int(float(raw)) <= 12:
                m = int(float(raw))
                year = int(chosen_month[:4])
            else:
                parsed = pd.to_datetime(raw, errors="raise")
                m, year = parsed.month, parsed.year
        except (ValueError, TypeError):
            raise ValueError(f"无法识别源文件月份：{raw}")
    month = f"{year}-{m:02d}"
    if month != chosen_month:
        raise ValueError(f"源文件月份 {month} 与所选考核月份 {chosen_month} 不一致。")
    return month

def parse_workbook(payload, month):
    from openpyxl import load_workbook
    book = load_workbook(BytesIO(payload), read_only=True, data_only=True)
    missing = [s for s in SHEETS if s not in book.sheetnames]
    if missing:
        book.close()
        raise ValueError("缺少工作表：" + "、".join(missing))
    rows = []
    counts = {}
    for sheet in IMPORT_SHEETS:
        if sheet not in book.sheetnames:
            continue
        ws = book[sheet]
        header_row = 1 if sheet == "台账" else 2
        headers = next(ws.iter_rows(min_row=header_row, max_row=header_row, values_only=True))
        columns = [str(v).strip() if v is not None and str(v).strip()
                   else f"未命名列_{i+1}" for i,v in enumerate(headers)]
        if sheet != "台账" and "月份" not in columns:
            book.close()
            raise ValueError(f"{sheet} 缺少月份字段")
        count = 0
        for source_row, values in enumerate(ws.iter_rows(min_row=header_row + 1, values_only=True), start=header_row + 1):
            # Preserve global original rows, except blank order numbers in 送仓时效.
            if not any(v is not None and str(v).strip() for v in values):
                continue
            data = {}
            for i, col in enumerate(columns):
                v = values[i] if i < len(values) else None
                if isinstance(v, (datetime, pd.Timestamp)):
                    v = v.isoformat()
                data[col] = "" if v is None else str(v)
            if sheet != "台账":
                parse_month(data.get("月份"), month)
            if sheet == "送仓时效" and not str(data.get("排柜单号", "")).strip():
                continue
            rows.append((month, sheet, source_row, json.dumps(data, ensure_ascii=False, default=str)))
            count += 1
        counts[sheet] = count
    book.close()
    return rows, counts

import kpi_compact as compact

@st.cache_data(ttl=7200, show_spinner=False, max_entries=128)
def cached_kpi(kind, month=None):
    with connect() as conn:
        compact.ensure(conn)
        return compact.batches(conn) if kind=="batches" else compact.results(conn,month)

def show_monthly_supplier_entry(df,user):
    st.title("港后供应商 KPI 考核")
    st.caption("仅保存月度绩效统计结果；原始明细请查阅本地 Excel。")
    batches=cached_kpi("batches")
    if batches.empty:
        st.info("尚无汇总结果，请管理员导入原始 Excel 或转换历史批次。")
        return
    month=st.selectbox("考核月份",batches.month.tolist())
    data=cached_kpi("results",month)
    suppliers=sorted(data.supplier.unique())
    supplier=st.selectbox("港后拖车供应商",[None]+suppliers,format_func=lambda x:"全部供应商" if x is None else x or "未填写港后拖车行")
    if supplier is not None:
        data=data.loc[data.supplier.eq(supplier)]
    regions=sorted(data.region.unique())
    region=st.selectbox("美国目的仓物流区域",[None]+regions,format_func=lambda x:"美国全区域" if x is None else x or "未填写区域")
    if region is not None:
        data=data.loc[data.region.eq(region)]
    summary,warnings=compact.summary(data)
    for col,row in zip(st.columns(5),summary.to_dict("records")):
        col.metric(row["指标"],row["指标值"])
    st.dataframe(summary,hide_index=True,use_container_width=True)
    for warning in warnings:
        st.warning(warning)
    st.caption("达标率 = 1 −（不达标记录数 − 供应商无责记录数）÷ 考核期间总记录数；总体按记录数汇总。")
    st.download_button("导出绩效汇总 CSV",summary.to_csv(index=False).encode("utf-8-sig"),file_name=f"{month}_KPI.csv")
