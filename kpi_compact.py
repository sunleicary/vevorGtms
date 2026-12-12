"""Compact KPI storage; raw source files remain with the uploader."""
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import pandas as pd
from kpi_summary import METRICS, DURATION_FIELDS, _number, _clean
from kpi_neon_queries import US_COUNTRIES
from db_backend import read_sql

def ensure(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS kpi_compact_batches (
        month TEXT PRIMARY KEY, source_file TEXT NOT NULL, sha256 TEXT NOT NULL,
        imported_at TEXT NOT NULL, row_count BIGINT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS kpi_compact_results (
        month TEXT NOT NULL REFERENCES kpi_compact_batches(month),
        supplier TEXT NOT NULL, region TEXT NOT NULL, metric TEXT NOT NULL,
        total BIGINT NOT NULL, failed BIGINT NOT NULL, exempt BIGINT NOT NULL,
        unknown BIGINT NOT NULL, PRIMARY KEY(month,supplier,region,metric))""")

def aggregate(rows):
    groups = defaultdict(lambda: [0,0,0,0])
    for month, metric, source_row, payload in rows:
        if metric not in METRICS:
            continue
        p = json.loads(payload) if isinstance(payload,str) else payload
        if _clean(p.get("目的仓国家")).upper() not in US_COUNTRIES:
            continue
        if metric == "送仓时效" and not _clean(p.get("排柜单号")):
            continue
        key = (month,_clean(p.get("港后拖车行")),_clean(p.get("目的仓物流区域")),metric)
        counts = groups[key]
        counts[0] += 1
        if metric == "港后提柜及时率":
            actual, standard = _number(p.get("超LFD天数")), 0
        else:
            actual = _number(p.get(DURATION_FIELDS[metric]))
            standard = _number(p.get("时效标准" if metric=="送仓准时率" else "标准时效"))
        if actual is None or standard is None:
            counts[3] += 1
        elif actual > standard:
            counts[1] += 1
            counts[2] += int(_clean(p.get("运营判责"))=="车队无责")
    return [(*key,*counts) for key,counts in sorted(groups.items())]

def save(conn, month, filename, payload, rows, replace=False):
    ensure(conn)
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))",("kpi_compact:"+month,))
    if conn.execute("SELECT 1 FROM kpi_compact_batches WHERE month=?",(month,)).fetchone() and not replace:
        raise ValueError("该月已有绩效结果，请确认覆盖。")
    results = aggregate(rows)
    if not results:
        raise ValueError("未识别到美国有效考核记录，未保存。")
    conn.execute("DELETE FROM kpi_compact_results WHERE month=?",(month,))
    conn.execute("""INSERT INTO kpi_compact_batches VALUES(?,?,?,?,?)
        ON CONFLICT(month) DO UPDATE SET source_file=excluded.source_file,
        sha256=excluded.sha256,imported_at=excluded.imported_at,row_count=excluded.row_count""",
        (month,filename,hashlib.sha256(payload).hexdigest(),datetime.now(timezone.utc).isoformat(),len(rows)))
    conn.executemany("INSERT INTO kpi_compact_results VALUES(?,?,?,?,?,?,?,?)",results)
    actual = read_sql("SELECT supplier,region,metric,total,failed,exempt,unknown FROM kpi_compact_results WHERE month=? ORDER BY supplier,region,metric",conn,(month,))
    expected = sorted(tuple(x[1:]) for x in results)
    if sorted(tuple(x) for x in actual.itertuples(index=False,name=None)) != expected:
        raise RuntimeError("绩效结果写入核对失败")
    return len(results)

def batches(conn):
    return read_sql("SELECT month,source_file,imported_at,row_count FROM kpi_compact_batches ORDER BY month DESC",conn)

def results(conn,month):
    return read_sql("SELECT supplier,region,metric,total,failed,exempt,unknown FROM kpi_compact_results WHERE month=?",conn,(month,))

def summary(frame):
    output,warnings=[],[]
    for metric in METRICS:
        part=frame.loc[frame.metric.eq(metric)]
        total,failed,exempt,unknown=(int(part[k].sum()) for k in ("total","failed","exempt","unknown"))
        ratio=1-(failed-exempt)/total if total and not unknown else None
        output.append({"指标":metric,"考核期间总记录数":total,"考核不达标记录数":failed,
            "供应商无责记录数":exempt,"指标值":f"{ratio:.2%}" if ratio is not None else "待核实"})
        if unknown:
            warnings.append(f"{metric}：{unknown:,} 条记录的考核状态无法判定，指标值暂不计算")
    return pd.DataFrame(output),warnings
