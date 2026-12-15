"""US terminal daily pickup observations. No changes to supplier billing."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd

def assess(rows, today, minimum=5, high=120, low=90):
    if not rows:
        return '暂无数据', '补充提柜记录'
    d, n, minutes, fee, source = rows[0]
    if (today-d).days not in (0,1):
        return '数据过期', '更新数据后复核'
    if n < minimum:
        return '样本不足', '补充当日样本'
    if minutes >= high:
        return '拥堵预警', '核实排队及预约，调整提柜计划'
    if minutes > low:
        return '持续观察', '跟踪周转时间'
    streak = 0
    for i, (day, count, value, rate, evidence) in enumerate(rows[:3]):
        if day != d-timedelta(days=i) or count < minimum or value > low:
            break
        streak += 1
    if streak == 3:
        return '连续恢复', '建议取消拥堵费' if fee > 0 else '继续监测'
    return '恢复观察', f'低位连续 {streak}/3 天'

def catalog(db):
    ports={'PNCT':'NJ · PNCT'}
    if db.execute("SELECT to_regclass('gtms_terminals_v2'), to_regclass('gtms_ports_v2')").fetchone()[0] and db.execute("SELECT to_regclass('gtms_ports_v2')").fetchone()[0]:
        for tid, name, state, port in db.execute("""SELECT t.terminal_id,t.terminal_name,p.state_code,p.port_name
            FROM gtms_terminals_v2 t JOIN gtms_ports_v2 p ON p.port_id=t.port_id
            WHERE p.country_code='US' ORDER BY p.state_code,t.terminal_name""").fetchall():
            if name and 'PNCT' not in name.upper() and 'PORT NEWARK CONTAINER TERMINAL' not in name.upper():
                ports[str(tid)]=f'{state or "US"} · {port} / {name} (#{tid})'
    return ports

def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS gtms_terminal_turn_daily(
        terminal TEXT, day TEXT, samples INTEGER NOT NULL, minutes REAL NOT NULL,
        fee REAL NOT NULL, evidence TEXT NOT NULL, editor TEXT, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(terminal,day))""")

def save(db, params):
    db.execute("""INSERT INTO gtms_terminal_turn_daily(terminal,day,samples,minutes,fee,evidence,editor)
      VALUES(?,?,?,?,?,?,?) ON CONFLICT(terminal,day) DO UPDATE SET samples=excluded.samples,
      minutes=excluded.minutes,fee=excluded.fee,evidence=excluded.evidence,editor=excluded.editor,
      updated_at=CURRENT_TIMESTAMP""",params)

def history(db):
    data={}
    for k,d,n,m,f,s in db.execute("SELECT terminal,day,samples,minutes,fee,evidence FROM gtms_terminal_turn_daily ORDER BY day DESC").fetchall():
        data.setdefault(k,[]).append((date.fromisoformat(d),n,m,f,s))
    return data

def show(user):
    import streamlit as st
    from db_backend import connect
    import auth
    st.title("美国码头拥堵监控")
    st.caption("按码头汇总进口重柜单提。周转时间从到达排队点至重柜出闸，含闸外等候。数据由运营人员录入，非实时港口接口。")
    with connect(None) as db:
        init(db)
        ports=catalog(db)
        data=history(db)
    for code in data:
        ports.setdefault(code,'历史码头 #'+code)
    with st.expander("预警规则 · 试行参数仅影响本次查看"):
        a,b,c=st.columns(3)
        high=a.number_input("拥堵线（分钟，含）",2,1440,120)
        low=b.number_input("恢复线（分钟，含）",1,high-1,min(90,high-1))
        minimum=c.number_input("每日最低样本量",1,10000,5)
        st.caption("仅采用码头当地今天或昨天的最新记录。连续三个自然日均达最低样本量且日中位数不超过恢复线，最新费率大于零时提示取消。缺报、停工日不跨天累计。")
    def local(k):
        state=ports[k].split(' · ')[0]
        zone='Los_Angeles' if state in ('CA','WA','OR') else 'Chicago' if state in ('TX','LA','AL','MS','IL') else 'New_York'
        return datetime.now(ZoneInfo('America/'+zone)).date()
    summary=[]
    for k,label in ports.items():
        rows=data.get(k,[])
        status,action=assess(rows,local(k),minimum,high,low)
        d,n,m,f,_=rows[0] if rows else (None,None,None,None,None)
        summary.append(dict(码头=label,状态=status,建议=action,最新日期=d,样本数=n,周转中位分钟=m,每柜美元=f))
    df=pd.DataFrame(summary)
    alerts=df[df.状态=='拥堵预警']
    cancel=df[df.建议=='建议取消拥堵费']
    missing=df.状态.isin(['暂无数据','数据过期','样本不足'])
    for col,title,num in zip(st.columns(4),['监控码头','拥堵预警','建议取消收费','待补数据'],[len(df),len(alerts),len(cancel),sum(missing)]):
        col.metric(title,int(num))
    for label in alerts.码头:
        st.error(f'{label} · 拥堵预警，请核实预约和司机排队记录。')
    for r in cancel.to_dict('records'):
        st.success(f"{r['码头']} · 建议取消拥堵费（每柜 ${r['每柜美元']:,.2f}）。请商务核实供应商、合同及停收生效日。")
    if missing.all():
        st.info('目前没有足够的新数据判断拥堵或恢复。请在下方录入每日数据。')
    active=st.checkbox('仅看有记录的码头',value=bool(data))
    st.dataframe(df[df.最新日期.notna()] if active else df,hide_index=True,use_container_width=True)
    key=st.selectbox('查看码头',list(ports),format_func=ports.get)
    if key=='PNCT':
        st.markdown('[PNCT 公告及闸口摄像头](https://www.pnct.net/)　·　[第三方周转记录](https://piertrucker.com/Place/NJPNCT)')
    rows=data.get(key,[])
    if rows:
        detail=pd.DataFrame(rows,columns=['日期','样本数','中位分钟','每柜美元','依据'])
        chart=detail.set_index('日期').sort_index()
        chart.index=pd.to_datetime(chart.index)
        st.line_chart(chart[['中位分钟']].asfreq('D').assign(拥堵线=high,恢复线=low))
        st.dataframe(detail,hide_index=True,use_container_width=True)
    rate=rows[0][3] if rows else (150.0 if key=='PNCT' else 0.0)
    st.caption(f'供应商报价参考 ${rate:,.2f}/柜，需按合同核实。预警不代表认可收费，提示不会更改账单。')
    units=st.number_input('预计适用该费率的柜量',0,1000000,0,key='units_'+key)
    st.metric('若全部取消，预计节省',f'${units*rate:,.2f}')
    if not (auth.is_admin(user) or user.get('role')=='港后运营人员'):
        return
    st.subheader('录入每日提柜数据')
    day=st.date_input('码头当地日期',value=local(key),max_value=local(key),key='date_'+key)
    old=next((r for r in rows if r[0]==day),None)
    with st.form('turn_'+key+str(day)):
        st.write(ports[key],str(day))
        n=st.number_input('当日去重提柜车次',1,100000,old[1] if old else 1)
        m=st.number_input('当日周转时间中位数（分钟）',0.0,1440.0,float(old[2]) if old else 0.0)
        fee=st.number_input('供应商拥堵费报价（美元/柜，已停收填 0）',0.0,10000.0,float(old[3] if old else rate))
        evidence=st.text_input('数据依据（车队名称、GPS 或闸口记录编号等）',old[4] if old else '')
        confirm=st.checkbox('确认覆盖该码头当日记录') if old else True
        if st.form_submit_button('保存并重新评估'):
            if not evidence.strip() or not m or not confirm:
                st.error('请填写有效时长、依据并确认已有记录的修改。')
            else:
                with connect(None) as db:
                    save(db,(key,day.isoformat(),n,m,fee,evidence.strip(),user.get('username','')))
                st.rerun()
