"""Global transport mode counts, based on actual imported TMS business orders."""
from html import escape
from datetime import date
from zoneinfo import ZoneInfo
from datetime import datetime
import pandas as pd
import streamlit as st
import altair as alt

MODES = ["卡车拖车费", "箱式火车-散卡", "火卡还异地", "火卡还原港", "全卡还异地", "全卡还原港"]
MISSING = ["未维护", "其他运输方式", "字段未采集"]
CATEGORIES = MODES + MISSING
COLORS = ["#3478D0", "#149C97", "#8A63D2", "#5366BE", "#E99434", "#35A36B", "#D34A55", "#64748B", "#A2AAB6"]
PALE = ["#E3F0FF", "#DDF8F5", "#F0E8FF", "#E6EAFF", "#FFF0DD", "#E3F7EA"]
ICONS = ["🚚", "🚆", "🚉", "🚢", "🚛", "⚓"]
PLACEHOLDERS = {"", "-", "--", "/", "nan", "none", "null", "nat", "n/a"}
COUNTRY_ALIASES = {"美国":"美国", "us":"美国", "usa":"美国", "america":"美国", "united states":"美国", "加拿大":"加拿大", "ca":"加拿大", "canada":"加拿大", "澳洲":"澳大利亚", "澳大利亚":"澳大利亚", "au":"澳大利亚", "australia":"澳大利亚", "英国":"英国", "uk":"英国", "gb":"英国", "united kingdom":"英国", "墨西哥":"墨西哥", "mx":"墨西哥", "mexico":"墨西哥"}

def text_values(values):
    return values.fillna("").astype(str).str.strip()

def categorize(values):
    normalized = text_values(values).str.replace(r"[‐‑–—－]", "-", regex=True).str.replace(r"\s*-\s*", "-", regex=True)
    result = normalized.where(normalized.isin(MODES), "其他运输方式")
    result = result.mask(normalized.str.casefold().isin(PLACEHOLDERS), "未维护")
    return result.mask(values.isna(), "字段未采集")

def prepare(frame):
    out = frame.copy()
    if "排柜单号" not in out or "ETA日期" not in out or "运输方式" not in out:
        return None
    out["排柜单号"] = text_values(out["排柜单号"])
    out = out.loc[~out["排柜单号"].str.casefold().isin(PLACEHOLDERS)].drop_duplicates("排柜单号", keep="last").copy()
    out["_eta"] = pd.to_datetime(out["ETA日期"], errors="coerce", format="mixed")
    out["运输方式分类"] = categorize(out["运输方式"])
    names = text_values(out.get("目的仓国家", pd.Series("", index=out.index)))
    out["国家"] = names.str.casefold().map(COUNTRY_ALIASES).fillna(names).replace("", "国家未填写")
    return out

def summarize(rows):
    return rows["运输方式分类"].value_counts().reindex(CATEGORIES, fill_value=0).astype(int)

def metric_card(label, n, total, color, pale, icon):
    pct = 100 * n / total if total else 0
    st.markdown(f'''
    <div style="background:linear-gradient(125deg,#fff 0%,{pale} 100%);border:1px solid {color}44;
      border-radius:18px;padding:18px 19px;box-shadow:0 4px 15px {color}15;min-height:132px;color:#182336;">
      <div style="display:flex;justify-content:space-between;align-items:center;font-size:15px;font-weight:600;">
        <span>{escape(label)}</span><span style="font-size:26px">{icon}</span></div>
      <div style="color:{color};font-size:38px;font-weight:750;letter-spacing:-1px;line-height:1.2;margin-top:8px">{n:,}
        <span style="font-size:13px;font-weight:500;color:#536174"> 单</span></div>
      <div style="margin:8px 0 0;font-size:12px;color:#536174">占全球单据 {pct:.1f}%</div>
      <div style="height:5px;background:#ffffffa8;border-radius:9px;margin-top:8px;overflow:hidden">
        <div style="height:100%;width:{pct:.2f}%;background:{color};border-radius:9px"></div></div>
    </div>''', unsafe_allow_html=True)

def show_transport_mode_dashboard(frame):
    left, right = st.columns([3, 2], vertical_alignment="center")
    with left:
        st.title("全球运输方式单据分析")
        st.caption("商务与费用结算 · 运输方式维护及出账准备")
    with right:
        today = datetime.now(ZoneInfo("America/New_York")).date()
        default = (today.replace(day=1), (pd.Timestamp(today) + pd.offsets.MonthEnd(0)).date())
        selected = st.date_input("ETA 日期范围（含起止日）", value=default, key="transport_mode_eta_range")
    if not isinstance(selected, (tuple, list)) or len(selected) != 2:
        st.info("请选择完整的 ETA 起止日期。")
        return
    start, end = selected
    if "运输方式" not in frame or (len(frame) and frame["运输方式"].isna().all()):
        st.warning("当前业务数据库尚未采集运输方式字段。请在「业务数据导入管理」重新导入包含「运输方式」的完整 TMS 台账；暂不显示虚构的分类数量。")
        return
    data = prepare(frame)
    if data is None:
        st.warning("当前台账缺少排柜单号或ETA日期，无法统计。")
        return
    scope = data.loc[data["_eta"].dt.date.between(start, end)].copy()
    total = len(scope)
    counts = summarize(scope)
    known = int(counts.loc[MODES].sum())
    missing = int(counts["未维护"])
    other = int(counts["其他运输方式"])
    uncollected = int(counts["字段未采集"])
    excluded = int(data["_eta"].isna().sum())
    st.caption(f"全球 · ETA {start:%Y-%m-%d} 至 {end:%Y-%m-%d} · 按排柜单号去重；ETA缺失或无效的 {excluded:,} 条记录不在日期范围内。")
    cols = st.columns(4)
    for c,(label,value) in zip(cols,[("全球单据总量",f"{total:,}"),("六类标准方式",f"{known:,}"),("未维护 / 未采集",f"{missing+uncollected:,}"),("其他方式",f"{other:,}")]):
        c.metric(label,value)
    if missing or uncollected:
        st.warning(f"待核实或维护运输方式：{missing:,} 单为空，{uncollected:,} 单未采集字段。请按业务要求在还柜前核对。")
    if other:
        st.info(f"{other:,} 单使用其他运输方式，未自动归入六类标准方式，请人工核对。")
    st.markdown("#### 六种运输方式")
    for base in (0,3):
        for col,idx in zip(st.columns(3), range(base,base+3)):
            with col:
                metric_card(MODES[idx],int(counts[MODES[idx]]),total,COLORS[idx],PALE[idx],ICONS[idx])
    if not total:
        st.info("当前ETA范围无单据。")
        return
    chart_left,chart_right = st.columns([1,1.25], gap="large")
    scale = alt.Scale(domain=CATEGORIES, range=COLORS)
    with chart_left:
        st.markdown("#### 全球方式构成")
        summary = pd.DataFrame({"运输方式":CATEGORIES, "单据数":counts.to_numpy()})
        summary["占比"] = summary["单据数"]/total
        chart = alt.Chart(summary.loc[summary["单据数"]>0]).mark_arc(innerRadius=70, outerRadius=115, padAngle=0.025).encode(
            theta=alt.Theta("单据数:Q"), color=alt.Color("运输方式:N",scale=scale, legend=alt.Legend(orient="bottom",columns=2,title=None)),
            tooltip=["运输方式:N",alt.Tooltip("单据数:Q",format=","),alt.Tooltip("占比:Q",format=".1%")]).properties(height=320)
        st.altair_chart(chart,use_container_width=True)
    with chart_right:
        st.markdown("#### 各目的仓国家分布")
        countries = scope.groupby("国家").size().sort_values(ascending=False)
        top = countries.head(12).index.tolist()
        dist = scope.loc[scope["国家"].isin(top)].groupby(["国家","运输方式分类"]).size().reset_index(name="单据数")
        chart = alt.Chart(dist).mark_bar(size=18,cornerRadiusEnd=3).encode(
            y=alt.Y("国家:N",sort=top,title=None),x=alt.X("单据数:Q",stack="zero",title="单据数量"),
            color=alt.Color("运输方式分类:N",scale=scale,legend=None),
            tooltip=["国家:N","运输方式分类:N",alt.Tooltip("单据数:Q",format=",")]).properties(height=max(320,len(top)*30))
        st.altair_chart(chart,use_container_width=True)
        if len(countries)>12: st.caption("图表显示单据量前12个国家，完整数据见下方汇总。")
    st.markdown("#### 各国家运输方式汇总")
    matrix=pd.crosstab(scope["国家"],scope["运输方式分类"]).reindex(columns=CATEGORIES,fill_value=0)
    matrix["合计"]=matrix.sum(axis=1)
    matrix=matrix.sort_values("合计",ascending=False).reset_index()
    st.dataframe(matrix,hide_index=True,use_container_width=True)
    st.download_button("导出国家汇总 CSV",matrix.to_csv(index=False).encode("utf-8-sig"),file_name="transport_modes_summary.csv",mime="text/csv",key="transport_mode_summary_export")
    st.markdown("#### 运输方式单据明细")
    country_col, mode_col = st.columns(2)
    country=country_col.selectbox("目的仓国家",["全球"]+sorted(scope["国家"].unique()),key="transport_mode_country")
    mode=mode_col.selectbox("运输方式",["全部"]+CATEGORIES,key="transport_mode_filter")
    detail=scope
    if country!="全球": detail=detail.loc[detail["国家"].eq(country)]
    if mode!="全部": detail=detail.loc[detail["运输方式分类"].eq(mode)]
    fields=["排柜单号","箱号","国家","目的仓物流区域","目的仓","港后拖车行","运输方式","运输方式分类","ETA日期","实际送仓时间","实际还柜日期"]
    visible=detail.reindex(columns=fields)
    st.caption(f"当前明细 {len(visible):,} 单")
    st.dataframe(visible,hide_index=True,use_container_width=True,height=340)
    st.download_button("导出当前明细 CSV",visible.to_csv(index=False).encode("utf-8-sig"),file_name="transport_modes_detail.csv",mime="text/csv",key="transport_mode_detail_export")
