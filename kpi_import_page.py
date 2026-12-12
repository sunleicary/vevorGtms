from datetime import datetime
import streamlit as st
from auth import is_admin
from monthly_supplier_entry import connect,parse_workbook,cached_kpi
import kpi_compact as compact

def show_monthly_supplier_import(df,user,import_only=False):
    st.title("国际物流服务商 KPI 数据导入")
    if not is_admin(user):
        st.error("仅系统管理员可导入。")
        return
    st.caption("原始 Excel 仅用于内存计算，不写入数据库。请自行保存原始文件。")
    batches=cached_kpi("batches")
    month=st.text_input("考核月份（YYYY-MM）",datetime.now().strftime("%Y-%m"))
    upload=st.file_uploader("上传 KPI Excel",type=["xlsx"])
    replace=st.checkbox("确认覆盖该月已有绩效结果") if month in batches.month.tolist() else False
    if upload is not None and st.button("计算并保存绩效结果",type="primary"):
        try:
            if datetime.strptime(month,"%Y-%m").strftime("%Y-%m")!=month:
                raise ValueError("月份格式错误")
            payload=upload.getvalue()
            rows,counts=parse_workbook(payload,month)
            with connect() as conn:
                n=compact.save(conn,month,upload.name,payload,rows,replace)
            cached_kpi.clear()
            st.success(f"保存并核对成功：{n} 组绩效结果；原始文件未写入数据库。")
        except Exception as exc:
            st.error(f"导入失败：{exc}")
    st.subheader("绩效导入记录")
    st.dataframe(cached_kpi("batches"),hide_index=True)
