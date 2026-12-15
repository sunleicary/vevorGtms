"""US terminal daily pickup observations. No changes to supplier billing."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd

import re
from urllib.request import Request, urlopen
from urllib.parse import urljoin
from lxml import html

HOME = 'https://piertrucker.com/'
REGIONS = {
    'la': ('洛杉矶 / 长滩','la'),
    'seattle': ('西雅图 / 塔科马','seattle'),
    'oakland': ('奥克兰','oakland'),
    'ny': ('纽约 / 新泽西 / 波士顿','ny'),
    'empties?site=10&nodiff': ('萨凡纳','savannah'),
    'virginia': ('弗吉尼亚 / 巴尔的摩','virginia'),
    'sc': ('南卡罗来纳','sc'),
    'houston': ('休斯顿 / 新奥尔良','houston'),
}

def minutes(value):
    match=re.fullmatch(r'(?:(\d+)h\s*)?(?:(\d+)m)?',value.strip())
    if match and value.strip():
        result=int(match[1] or 0)*60+int(match[2] or 0)
        return result or None

def parse_home(raw):
    doc=html.fromstring(raw)
    for span in doc.xpath('//span[contains(@class,"d-none")]'):
        span.drop_tree()
    links={a.strip('/').lower() for a in doc.xpath('//a/@href')}
    stats={}
    for table in doc.xpath('//table'):
        headers=[e.text_content().strip() for e in table.xpath('.//th')]
        if headers[:8]!=['Turn Time','2h','24h','7d','30d','90d','Dwell Time','Turns']:
            continue
        for tr in table.xpath('.//tr'):
            cells=[e.text_content().strip() for e in tr.xpath('./td')]
            if len(cells)==8:
                stats[cells[0].lower()]=[minutes(v) for v in cells[1:6]]+[cells[6] or None,cells[7] or None]
    if not any(code in stats for _,code in REGIONS.values()):
        raise ValueError('无法识别首页周转表')
    return [(region,code.upper() if code in stats else '—',urljoin(HOME,path) if path in links else HOME,
             *stats.get(code,[None]*7)) for path,(region,code) in REGIONS.items() if path in links or code in stats]

def fetch_home():
    with urlopen(Request(HOME,headers={'User-Agent':'VevorGtms/1.0'}),timeout=10) as response:
        rows=parse_home(response.read().decode('utf-8'))
    return rows,datetime.now(ZoneInfo('America/New_York')).strftime('%Y-%m-%d %H:%M %Z')

def morning(st,high,low,user):
    from db_backend import connect
    from port_morning import ET,URL,LEVELS,schema,read,sync,parse_notice
    import auth,json
    now=datetime.now(ET)
    today=now.date().isoformat()
    with connect(None) as db:
        schema(db)
        # Verified official bulletin, independently archived before scheduler startup.
        first=parse_notice('<h3>December 14, 2026</h3><p>Gate Conditions : @ 6am - MODERATE</p>')
        db.execute("""INSERT INTO gtms_port_morning(source,day,stamp,payload,problem)
          VALUES(?,?,?,?,?) ON CONFLICT(source,day) DO UPDATE SET payload=excluded.payload,stamp=excluded.stamp,problem=excluded.problem WHERE gtms_port_morning.payload IS NULL""",
          ('PNCT',first['day'],'2026-12-14 官网人工核对',json.dumps(first),''))
        pn=read(db,'PNCT')
        area=read(db,'PierTrucker')
    st.caption("每日 08:00 美东时间同步 · 页面每 15 分钟检查数据库 · 采集时间与官方观测时间分别记录")
    due=now.hour>=8 and any(not items or items[0][0]!=today for items in (pn,area))
    manual=auth.is_admin(user) and st.button("补采今日公告及港区数据",disabled=now.hour<8)
    if manual or (due and (now.hour,now.minute)>=(8,30)):
        with st.spinner("补采今日数据"):
            sync(connect,lambda:fetch_home()[0])
        with connect(None) as db:
            pn=read(db,'PNCT')
            area=read(db,'PierTrucker')
    st.subheader("PNCT 专项监控 · 纽瓦克港")
    st.markdown(f"[PNCT 官方每日运营公告]({URL})")
    if pn and pn[0][0]==today and pn[0][2]:
        _,stamp,item,_=pn[0]
        a,b,c=st.columns(3)
        a.metric("官方闸口繁忙程度",LEVELS[item['level']])
        b.metric("公告日期",item['day'])
        c.metric("观测时间 · 美东",item['time'])
        st.caption(item['original']+' · '+stamp)
    else:
        st.warning(pn[0][3] if pn and pn[0][0]==today else '今日尚无公告记录，请查看下方历史。')
    records=[{'日期':day,'观测时间':v['time'] if v else '—','繁忙程度':LEVELS[v['level']] if v else '未知',
              '官方原文':v['original'] if v else error,'采集记录':stamp} for day,stamp,v,error in pn]
    st.dataframe(pd.DataFrame(records),hide_index=True,use_container_width=True,height=215)
    st.caption('最近 90 条同步记录。官方等级反映观测时点的闸口状况，单独用于复核，不会自动改变拥堵费。')
    st.subheader("美国港区周转时间")
    if area and area[0][0]==today and area[0][2]:
        _,stamp,rows,_=area[0]
        st.caption(f'[PierTrucker 首页]({HOME}) · 采集于 {stamp} · 各时间窗口截至采集时，来源未注明生成时间。')
    else:
        st.warning(area[0][3] if area and area[0][0]==today else '今日尚未同步港区数据，暂停预警。')
        return
    result=[]
    for region,code,url,two,day,week,month,quarter,dwell,turns in rows:
        status=('⚪ 暂无2小时数据' if two is None else '🔴 拥堵预警' if two>=high else
                '🟠 关注' if two>low else '🟢 低位')
        result.append({'区域入口':region,'统计范围':code,'2小时信号':status,'2小时':two,'24小时':day,
                       '7天':week,'30天':month,'90天':quarter,'堆存时长':dwell,'Turns':turns,'详情':url})
    flagged=[r['统计范围'] for r in result if r['2小时信号'].startswith('🔴')]
    if flagged:
        st.error('近 2 小时周转达到预警线 · '+'、'.join(flagged))
    st.dataframe(pd.DataFrame(result),hide_index=True,use_container_width=True,
                 column_config={'详情':st.column_config.LinkColumn('详情',display_text='查看')})
    st.caption('周转时间单位为分钟。统计范围沿用首页原始标签，区域入口可能覆盖多个港口。空值表示来源未提供，详情可能需要登录。港区信号仅供调度参考，停收费建议依据下方单码头记录。')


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
        for row in db.execute("""SELECT t.terminal_id,t.terminal_name,p.state_code,p.port_name
            FROM gtms_terminals_v2 t JOIN gtms_ports_v2 p ON p.port_id=t.port_id
            WHERE p.country_code='US' ORDER BY p.state_code,t.terminal_name""").fetchall():
            tid,name,state,port=(row[i] for i in range(4))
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
    for row in db.execute("SELECT terminal,day,samples,minutes,fee,evidence FROM gtms_terminal_turn_daily ORDER BY day DESC").fetchall():
        k,d,n,m,f,s=(row[i] for i in range(6))
        data.setdefault(k,[]).append((date.fromisoformat(d),n,m,f,s))
    return data

def show(user):
    import streamlit as st
    from db_backend import connect
    import auth
    st.title("美国码头拥堵监控")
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
    @st.fragment(run_every=900)
    def snapshots():
        morning(st,high,low,user)
    snapshots()
    st.subheader('单码头监控与拥堵费复核')
    st.caption("运营人员录入进口重柜单提数据，从排队至出闸，含闸外等候。")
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
        st.info('单码头目前没有足够的新数据判断拥堵或恢复。请在下方录入每日数据。')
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

