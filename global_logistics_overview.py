import pandas as pd
import streamlit as st
from datetime import date

def summarize(df, year, cutoff):
    d = df.copy()
    def col(name):
        return d.get(name, pd.Series("", index=d.index))
    def dt(name):
        return pd.to_datetime(col(name), errors="coerce", format="mixed")
    if "ETDDATE" not in d or "ATD日期" not in d or "目的仓国家" not in d:
        raise ValueError("数据库缺少 ETDDATE、ATD日期或目的仓国家，请重新导入完整数据。")
    d = d.loc[dt("ETDDATE").dt.year.eq(year) & ~col("是否退运").fillna("").astype(str).str.strip().isin(["是","Yes","YES","1"])].copy()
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
    st.title("全球国际物流运营总览")
    a,b = st.columns(2)
    year = a.number_input("计划发运年度（ETDDATE）", min_value=2000,max_value=2100,value=2026,step=1)
    cutoff = b.date_input("状态统计截止日", value=date.today())
    st.caption("按目的仓国家及排柜单号统计；柜量非TEU。实际到港或送仓优先于实际离港；待发运仅表示缺少实际发运证据。")
    try:
        d,s = summarize(df,year,cutoff)
    except ValueError as e:
        st.error(str(e)); return
    if d.empty:
        st.info("当前年度没有符合条件的记录"); return
    missing = [c for c in ["ATA日期","卸货港ATA日期","实际送仓时间","是否退运"] if c not in df]
    if missing:
        st.warning("数据库缺少字段："+ "、".join(missing)+"；统计可能偏差，请重新导入完整数据。")
    for c,k in zip(st.columns(4),s.columns):
        c.metric(k,f"{int(s[k].sum()):,}")
    st.subheader("各国海柜运输状态")
    st.bar_chart(s[["已到港或到仓","运输途中","待发运"]],horizontal=True)
    st.dataframe(s,use_container_width=True)
    st.download_button("下载国家汇总 CSV",s.to_csv().encode("utf-8-sig"),"global_logistics_summary.csv","text/csv")
    st.subheader("货柜明细")
    countries = st.multiselect("目的国家",s.index.tolist())
    states = st.multiselect("运输状态",["已到港或到仓","运输途中","待发运"])
    if countries: d=d[d["国家"].isin(countries)]
    if states: d=d[d["运输状态"].isin(states)]
    fields = ["排柜单号","箱号","国家","运输状态","始发港口","卸货港","船公司","ETDDATE","ATD日期","ATA日期","卸货港ATA日期","实际送仓时间"]
    st.dataframe(d[[c for c in fields if c in d]],hide_index=True,use_container_width=True)
