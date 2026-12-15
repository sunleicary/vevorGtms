"""Savannah release monitoring, sharing GPA's existing hourly quota and cache."""
import json
from datetime import datetime, timezone
import pandas as pd
from db_backend import connect, read_sql
import savannah_gpa as api

def candidates():
    with connect(None) as db:
        df=read_sql('SELECT * FROM containers',db)
    def col(k):
        return df[k].fillna('').astype(str) if k in df else pd.Series('',index=df.index)
    region=col('目的仓物流区域').str.contains(r'萨凡纳|萨瓦纳|savannah|\bSAV\b',case=False,regex=True)
    country=col('目的仓国家').str.strip().str.lower().isin(['美国','us','usa','america','united states','united states of america'])
    arrived=pd.to_datetime(col('ATA日期'),errors='coerce',utc=True,format='mixed').le(pd.Timestamp.now(tz='UTC'))
    picked=col('进口实际提箱时间').str.strip().ne('')
    numbers=col('箱号').str.upper().str.replace(r'[ -]','',regex=True)
    return sorted(set(numbers[region & country & arrived & ~picked & numbers.str.fullmatch(r'[A-Z]{4}[0-9]{7}')]))

def snapshots(records):
    with connect(None) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS gtms_sav_release_history(
            number text NOT NULL, checked timestamptz NOT NULL, payload text NOT NULL,
            PRIMARY KEY(number,checked))""")
        for n,(row,stamp) in records.items():
            if row and stamp:
                db.execute('INSERT INTO gtms_sav_release_history(number,checked,payload) VALUES(?,?,?) ON CONFLICT DO NOTHING',
                           (n,stamp,json.dumps(row,ensure_ascii=False)))
        rows=db.execute("""SELECT number,checked,payload FROM (
            SELECT number,checked,payload,row_number() OVER(PARTITION BY number ORDER BY checked DESC) AS rn
            FROM gtms_sav_release_history WHERE number=ANY(?)) t WHERE rn<=2 ORDER BY checked DESC""",(list(records),)).fetchall()
    history={}
    for r in rows:
        history.setdefault(r['number'],[]).append((r['checked'],json.loads(r['payload'])))
    return history

def show(admin):
    import streamlit as st
    st.subheader('海柜释放监控 · 萨凡纳')
    st.caption('已到港、台账未提柜；共享 GPA 每小时一次、最多50柜的查询额度。GPA 不提供港口或航司 LFD。')
    try:
        creds=api.load_credentials(st)
        ids=candidates()
        after,records=api.cached(ids)
        now=datetime.now(timezone.utc)
        due=[n for n in ids if n not in records or (now-records[n][1]).total_seconds()>=7200]
        due.sort(key=lambda n:records[n][1] if n in records else datetime.min.replace(tzinfo=timezone.utc))
        snapshots(records)
        if after:
            st.info('下次可请求港口时间：'+after.astimezone(api.ET).strftime('%m/%d %H:%M:%S %Z'))
        if admin and st.button('采集待更新海柜（最多50柜）',disabled=bool(after or not creds or not due)):
            try:
                with st.spinner('正在批量查询 GPA…'):
                    with api.diagnostics(st,admin) as trace:
                        api.request_units(due[:50],api.token(creds,trace),trace)
                st.success('本轮已请求 '+str(len(due[:50]))+' 柜')
                after,records=api.cached(ids)
            except api.LookupFailure as exc:
                st.warning(str(exc))
        history=snapshots(records)
        data=[]
        for n in ids:
            row,stamp=records.get(n,({},None))
            row=row or {}
            fresh=bool(stamp and (datetime.now(timezone.utc)-stamp).total_seconds()<7200)
            status=api.describe(row) if row else '未匹配'
            h=history.get(n,[])
            new=bool(fresh and len(h)>1 and api.describe(h[1][1])=='不可提' and status=='可提')
            data.append({'柜号':n,'综合状态':status if fresh else '待核实','最近查询结果':status,
                '航司放行':api.display(row.get('lineStatus')),'海关放行':api.display(row.get('customsStatus')),
                '其他扣留':api.display(row.get('hasOtherHolds')),'保税转运':api.display(row.get('inbondStatus')),
                '新可提':new,'采集时间':stamp.astimezone(api.ET).strftime('%m/%d %H:%M:%S %Z') if stamp else '未采集'})
        a,b,c=st.columns(3)
        a.metric('待提柜监控范围',len(ids))
        b.metric('当前可提',sum(x['综合状态']=='可提' for x in data))
        c.metric('新可提',sum(x['新可提'] for x in data))
        st.dataframe(data,hide_index=True,use_container_width=True)
        st.caption('超过两小时的数据标为待核实。当前支持管理员手动采集，后台自动调度尚未启用。')
    except Exception:
        st.error('释放监控读取失败，请检查数据库和 GPA 接口配置。')
