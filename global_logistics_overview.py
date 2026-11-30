import pandas as pd
import streamlit as st
from datetime import date

def summarize(df, year, cutoff, start_date=None, end_date=None):
    d = df.copy()
    def col(name):
        return d.get(name, pd.Series("", index=d.index))
    def dt(name):
        return pd.to_datetime(col(name), errors="coerce", format="mixed")
    if "ETDDATE" not in d or "ATD日期" not in d or "目的仓国家" not in d:
        raise ValueError("数据库缺少 ETDDATE、ATD日期或目的仓国家，请重新导入完整数据。")
    d = d.loc[dt("ETDDATE").dt.year.eq(year) & ~col("是否退运").fillna("").astype(str).str.strip().isin(["是","Yes","YES","1"])].copy()
    if start_date is not None and end_date is not None:
        d = d.loc[dt("ETDDATE").ge(pd.Timestamp(start_date)) & dt("ETDDATE").lt(pd.Timestamp(end_date)+pd.Timedelta(days=1))].copy()
    end = pd.Timestamp(cutoff) + pd.Timedelta(days=1)
    def occurred(name):
        return dt(name).lt(end)
    arrived = occurred("ATA日期") | occurred("卸货港ATA日期") | occurred("实际送仓时间")
    departed = occurred("ATD日期")
    d["运输状态"] = "待发运"
    d.loc[departed, "运输状态"] = "运输途中"
    d.loc[arrived, "运输状态"] = "已到港或到仓"
    aliases = {"AMERICA":"美国","USA":"美国","UNITED STATES":"美国","CANADA":"加拿大","CZECH REPUBLIC":"捷克","FRANCE":"法国","POLAND":"波兰","ITALY":"意大利","SPAIN":"西班牙","AUSTRALIA":"澳大利亚","UNITED KINGDOM":"英国","MEXICO":"墨西哥","CHINA":"中国"}
    d["国家"] = col("目的仓国家").fillna("").astype(str).str.strip().str.upper().replace(aliases).replace("", "未填写")
    states = ["已到港或到仓","运输途中","待发运"]
    summary = pd.crosstab(d["国家"], d["运输状态"]).reindex(columns=states, fill_value=0)
    summary.insert(0,"计划总柜量",summary.sum(axis=1))
    return d, summary.sort_values("计划总柜量",ascending=False)

def show_global_logistics(df):
    st.title("全球物流指挥中心 V2.0")
    a,b = st.columns(2)
    year = a.number_input("计划发运年度（ETDDATE）", min_value=2000,max_value=2100,value=2026,step=1)
    cutoff = b.date_input("状态统计截止日", value=date.today())
    period = st.date_input("计划发运日期范围（ETDDATE）", value=(date(year,1,1),date(year,12,31)), min_value=date(year,1,1),max_value=date(year,12,31),key=f"global_period_{year}")
    if not isinstance(period,(tuple,list)) or len(period)!=2:
        st.info("请选择完整的起止日期"); return
    st.caption("按目的仓国家及排柜单号统计；柜量非TEU。实际到港或送仓优先于实际离港；待发运仅表示缺少实际发运证据。")
    try:
        d,s = summarize(df,year,cutoff,*period)
    except ValueError as e:
        st.error(str(e)); return
    if d.empty:
        st.info("当前年度没有符合条件的记录"); return
    missing = [c for c in ["ATA日期","卸货港ATA日期","实际送仓时间","是否退运"] if c not in df]
    if missing:
        st.warning("数据库缺少字段："+ "、".join(missing)+"；统计可能偏差，请重新导入完整数据。")
    show_global_map(s)
    for c,k in zip(st.columns(4),s.columns):
        c.metric(k,f"{int(s[k].sum()):,}")
    st.subheader("各国海柜运输状态")
    st.bar_chart(s[["已到港或到仓","运输途中","待发运"]],horizontal=True)
    s["全球占比%"] = (100*s["计划总柜量"]/s["计划总柜量"].sum()).round(2)
    st.dataframe(s,use_container_width=True)
    st.download_button("下载国家汇总 CSV",s.to_csv().encode("utf-8-sig"),"global_logistics_summary.csv","text/csv")
    show_control_tower(d, cutoff, year)
    st.subheader("货柜明细")
    countries = st.multiselect("目的国家",s.index.tolist())
    states = st.multiselect("运输状态",["已到港或到仓","运输途中","待发运"])
    if countries: d=d[d["国家"].isin(countries)]
    if states: d=d[d["运输状态"].isin(states)]
    fields = ["排柜单号","箱号","国家","运输状态","始发港口","卸货港","船公司","ETDDATE","ATD日期","ATA日期","卸货港ATA日期","实际送仓时间"]
    st.dataframe(d[[c for c in fields if c in d]],hide_index=True,use_container_width=True)


def show_control_tower(d, cutoff, year):
    import pydeck as pdk
    d = d.copy()
    end = pd.Timestamp(cutoff) + pd.Timedelta(days=1)
    def dt(c):
        return pd.to_datetime(d.get(c,pd.Series("",index=d.index)),errors="coerce",format="mixed")
    def occurred(*cols):
        return pd.concat([dt(c).lt(end) for c in cols],axis=1).any(axis=1)
    def labels(c):
        return d.get(c,pd.Series("",index=d.index)).fillna("").astype(str).str.strip().replace("","未记录")
    tabs=st.tabs(["全链路","月度趋势","始发港","船公司","到港预测"])
    with tabs[0]:
        milestones=[("已提空箱",["出口实际提箱日期"]),("已装柜",["装柜完成时间"]),("已进港",["进港时间"]),("海运途中",["ATD日期"]),("已到卸货港",["卸货港ATA日期"]),("已到目的港/站",["ATA日期","目的港/站卸柜日期"]),("港后运输",["进口实际提箱时间"]),("已送仓",["实际送仓时间","实际到海外仓日期","到仓时间-海外仓"]),("已提空柜",["实际提空柜日期-车队","实际提空柜日期-海外仓"]),("已还空",["实际还柜日期"])]
        d["全链路阶段"]="待提箱/无实际节点"
        for stage,cols in milestones:
            d.loc[occurred(*cols),"全链路阶段"]=stage
        stages=["待提箱/无实际节点"]+[m[0] for m in milestones]
        table=pd.crosstab(d["国家"],d["全链路阶段"]).reindex(columns=stages,fill_value=0)
        st.bar_chart(table.sum().rename("柜量"))
        st.dataframe(table,use_container_width=True)
        st.caption("按截止日已记录的最靠后实际节点互斥归类；缺少铁路专属事件时不推断铁路在途。")
        missing=[c for _,cols in milestones for c in cols if c not in d]
        if missing: st.warning("缺失节点字段，需重新导入："+ "、".join(missing))
    with tabs[1]:
        countries=st.multiselect("月度趋势国家",sorted(d["国家"].unique()),key="tower_month_country")
        mask=d["国家"].isin(countries) if countries else pd.Series(True,index=d.index)
        plan=dt("ETDDATE"); actual=dt("ATD日期")
        monthly=pd.DataFrame({"计划发运":plan[mask & plan.dt.year.eq(year)].dt.month.value_counts(),"实际发运":actual[mask & actual.dt.year.eq(year) & actual.lt(end)].dt.month.value_counts()}).reindex(range(1,13)).fillna(0).astype(int)
        monthly.index=[f"{year}-{m:02d}" for m in monthly.index]
        st.line_chart(monthly); st.dataframe(monthly)
        st.caption("同一计划年度货柜队列；跨年度实际发运不计入本年度月度实际量。")
    for tab,field in [(tabs[2],"始发港口"),(tabs[3],"船公司")]:
        with tab:
            if field not in d: st.warning("缺少"+field+"，请重新导入完整源表")
            t=pd.crosstab(labels(field),d["运输状态"]).reindex(columns=["已到港或到仓","运输途中","待发运"],fill_value=0)
            t.insert(0,"总柜量",t.sum(axis=1))
            t["占比%"]=(100*t["总柜量"]/max(1,len(d))).round(2)
            t=t.sort_values("总柜量",ascending=False)
            st.bar_chart(t["总柜量"].head(15),horizontal=True)
            st.dataframe(t,use_container_width=True)
            st.download_button("导出"+field,t.to_csv().encode("utf-8-sig"),field+".csv",key="tower_"+field)
    with tabs[4]:
        eta=dt("ETA日期").fillna(dt("目的港预计卸柜时间")).fillna(dt("ETA（计算）")).fillna(dt("ETA(计算)"))
        pending=~occurred("ATA日期","目的港/站卸柜日期","实际送仓时间","实际到海外仓日期","实际还柜日期")
        start=pd.Timestamp(cutoff).normalize()+pd.Timedelta(days=1)
        forecast=pd.DataFrame(index=sorted(d["国家"].unique()))
        for n in [7,14,30]:
            forecast[f"未来{n}天"]=d.loc[pending & eta.ge(start) & eta.lt(start+pd.Timedelta(days=n))].groupby("国家").size()
        forecast["已逾期未确认到达"]=d.loc[pending & eta.lt(start)].groupby("国家").size()
        forecast["无ETA"]=d.loc[pending & eta.isna()].groupby("国家").size()
        forecast=forecast.fillna(0).astype(int)
        st.dataframe(forecast,use_container_width=True)
        st.bar_chart(forecast[["未来7天","未来14天","未来30天"]],stack=False)
        st.caption("累计窗口，不可相加；按目的港/站ETA计划预测，包含尚未发运货柜，并非实时船舶预测。")
        st.download_button("导出到港预测",forecast.to_csv().encode("utf-8-sig"),"arrival_forecast.csv")


def show_global_map(summary):
    import pydeck as pdk
    st.subheader("全球海柜运输分布地图")
    europe=set("法国 捷克 波兰 意大利 西班牙 英国 德国 荷兰 比利时 奥地利 瑞士 葡萄牙 爱尔兰 丹麦 瑞典 挪威 芬兰 希腊 匈牙利 罗马尼亚 保加利亚 斯洛伐克 斯洛文尼亚 克罗地亚 爱沙尼亚 拉脱维亚 立陶宛 卢森堡 冰岛 马耳他 乌克兰 塞尔维亚 黑山 阿尔巴尼亚 北马其顿 波黑 摩尔多瓦 白俄罗斯 俄罗斯 塞浦路斯 欧洲".split())
    europe.update(["FRANCE","CZECHIA","CZECH REPUBLIC","POLAND","ITALY","SPAIN","UNITED KINGDOM","UK","GERMANY","NETHERLANDS","BELGIUM","AUSTRIA","SWITZERLAND","PORTUGAL","IRELAND","DENMARK","SWEDEN","NORWAY","FINLAND","GREECE","HUNGARY","ROMANIA","BULGARIA","SLOVAKIA","SLOVENIA","CROATIA","ESTONIA","LATVIA","LITHUANIA","LUXEMBOURG","ICELAND","MALTA","UKRAINE","SERBIA","MONTENEGRO","ALBANIA","NORTH MACEDONIA","BOSNIA AND HERZEGOVINA","MOLDOVA","BELARUS","RUSSIA","CYPRUS","EUROPE"])
    cols=["计划总柜量","已到港或到仓","运输途中","待发运"]
    total=int(summary["计划总柜量"].sum())
    grouped=summary[cols].groupby(summary.index.map(lambda c:"欧洲" if str(c).strip().upper() in europe else c)).sum()
    coords={"美国":(-98,36),"加拿大":(-106,60),"欧洲":(15,50),"澳大利亚":(134,-25),"墨西哥":(-102,18),"中国":(104,35)}
    offsets={"美国":[-15,0],"加拿大":[-15,-20],"墨西哥":[-15,35],"欧洲":[12,-15],"中国":[12,-15],"澳大利亚":[-15,10]}
    points=[]
    for country,row in grouped.iterrows():
        if country not in coords: continue
        n,done,transit,waiting=(int(row[c]) for c in cols)
        share=100*n/max(1,total)
        label=f"{country}  {share:.2f}%\n总柜量 {n:,}\n已运达 {done:,}\n运输途中 {transit:,}\n计划待发 {waiting:,}"
        points.append(dict(country=country,position=list(coords[country]),origin=[121.5,31.2],label=label,count=n,radius=6,offset=offsets[country],anchor="end" if offsets[country][0]<0 else "start"))
    if points:
        # Explicit glyph set avoids missing CJK characters in the default ASCII atlas.
        glyphs=sorted(set("".join(p["label"].replace("\n","") for p in points)))
        layers=[
            pdk.Layer("ArcLayer",[p for p in points if p["country"]!="中国"],get_source_position="origin",get_target_position="position",get_width=1,get_source_color=[230,150,50,100],get_target_color=[40,130,220,100]),
            pdk.Layer("ScatterplotLayer",points,get_position="position",get_radius="radius",radius_units="pixels",get_fill_color=[30,100,180,220],pickable=True),
            pdk.Layer("TextLayer",points,get_position="position",get_text="label",get_size=14,size_units="pixels",get_color=[20,35,55,255],get_text_anchor="anchor",get_alignment_baseline="'center'",get_pixel_offset="offset",background=True,get_background_color=[255,255,255,245],background_padding=[8,6],font_settings={"sdf":False},character_set=glyphs,font_family="'Noto Sans CJK SC', 'Microsoft YaHei', 'PingFang SC', sans-serif",pickable=True)
        ]
        st.pydeck_chart(pdk.Deck(layers=layers,initial_view_state=pdk.ViewState(latitude=25,longitude=10,zoom=1.15),map_style="https://basemaps.cartocdn.com/gl/positron-gl-style/style.json",tooltip={"text":"{label}"}),height=650)
    st.caption("欧洲仅在地图合并；全球占比以同期全部国家总柜量为分母。连线仅为示意。")
    # Always-visible accessible backup, independent of WebGL/font loading.
    cards=st.columns(3)
    for i,(country,row) in enumerate(grouped.sort_values("计划总柜量",ascending=False).iterrows()):
        with cards[i%3]:
            n=int(row["计划总柜量"])
            st.metric(f"{country} · {100*n/max(1,total):.2f}%",f"{n:,} 柜")
            st.caption(f"已运达 {int(row['已到港或到仓']):,} ｜ 在途 {int(row['运输途中']):,} ｜ 待发 {int(row['待发运']):,}")
    unmapped=grouped.loc[~grouped.index.isin(coords)]
    if not unmapped.empty:
        st.warning("尚未配置地图坐标："+ "、".join(unmapped.index))
