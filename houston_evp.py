"""Read-only Port Houston EVP lookup. Never persist tokens or credentials."""
import json
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError

TOKEN = "https://auth-v1.america.naviscloudops.com/auth/realms/phaprod/protocol/openid-connect/token"
UNITS = "https://api.america.naviscloudops.com/v3/evp/inventory/units/"
CT = ZoneInfo("America/Chicago")
FIELDS = ("unitId,category,line,transitState,stopFlags.stoppedRoad,impediments.impedimentRoad,"
          "timestamps.timeIn,timestamps.timeOut,ufvFlex.flexDate02,ufvBilling.lineLastFreeDay,"
          "ufvBilling.paidThruDay,actualIbVisit.visitId")


class LookupFailure(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(request, stage):
    try:
        with build_opener(NoRedirect).open(request, timeout=15) as response:
            obj = json.load(response)
        if isinstance(obj, dict):
            return obj
    except HTTPError as exc:
        hint = {401: "请核对港口凭据", 403: "请核对接口授权", 429: "请稍后重试"}.get(exc.code, "请联系管理员")
        raise LookupFailure(f"{stage}失败（HTTP {exc.code}），{hint}。") from None
    except (OSError, ValueError):
        pass
    raise LookupFailure(stage + "未收到有效响应，请检查网络或稍后重试。")


def lookup(number, client, secret):
    number = re.sub(r"[ -]", "", number.strip().upper())
    if not re.fullmatch(r"[A-Z]{4}[0-9]{7}", number):
        raise LookupFailure("请输入完整柜号（4 位英文字母和 7 位数字）。")
    body = urlencode(dict(client_id=client, client_secret=secret, grant_type="client_credentials"))
    token = fetch(Request(TOKEN, data=body.encode()), "港口认证").get("access_token")
    if not isinstance(token, str) or not token or re.search(r"\s", token):
        raise LookupFailure("认证响应缺少有效令牌。")
    query = urlencode(dict(operator="POHA", predicate="unitId=" + number, fields=FIELDS))
    result = fetch(Request(UNITS + "?" + query, headers={"Authorization": "Bearer " + token}), "柜号查询")
    rows = result.get("content")
    if not isinstance(rows, list):
        raise LookupFailure("港口返回结构异常，无法判断状态。")
    matches = [r for r in rows if isinstance(r, dict) and r.get("unitId") == number]
    if rows and not matches:
        raise LookupFailure("港口响应与柜号不匹配，已停止显示。")
    return matches, bool(result.get("paging"))


def field(row, path):
    for key in path.split("."):
        if not isinstance(row, dict) or key not in row:
            return None
        row = row[key]
    return row


def local(value, date_only=False):
    if value is None or value == "":
        return "未返回"
    try:
        raw = str(value)
        if re.fullmatch(r"\d{4}-\d\d-\d\d", raw):
            return raw
        dt = (datetime.fromtimestamp(int(raw) / 1000, timezone.utc) if raw.isdigit()
              else datetime.fromisoformat(raw.replace("Z", "+00:00")))
        if not dt.tzinfo:
            return raw
        return dt.astimezone(CT).strftime("%Y-%m-%d" if date_only else "%Y-%m-%d %H:%M %Z")
    except (ValueError, OverflowError, OSError):
        return "日期待核实"


def summary(row):
    state = row.get("transitState")
    stop = field(row, "stopFlags.stoppedRoad")
    hold = str(field(row, "impediments.impedimentRoad") or "").strip()
    status = "待核实"
    if field(row, "timestamps.timeOut") or state == "S70_DEPARTED":
        status = "已离场"
    elif not row.get("category"):
        status = "待核实"
    elif row.get("category") != "IMPRT":
        status = "非进口记录"
    elif state and state != "S40_YARD":
        status = "非在场状态"
    elif stop is True:
        status = "不可提 · 存在限制"
    elif state == "S40_YARD" and stop is False and not hold:
        status = "可提（港口状态）"

    def flag(pattern):
        if re.search(pattern, hold, re.I):
            return "存在限制"
        return "未见该限制" if hold or stop is False else "未知"

    return {"提柜判断": status, "进港航次": field(row, "actualIbVisit.visitId") or "未返回",
            "航司": row.get("line") or "未知", "类别": row.get("category") or "未知", "状态码": state or "未知",
            "公路提柜限制": "有" if stop is True else "无" if stop is False else "未知",
            "航司 / 运费": flag("LINE|FREIGHT"), "海关": flag("CUSTOMS"),
            "港口 LFD": local(field(row, "ufvFlex.flexDate02"), True),
            "航司 LFD": local(field(row, "ufvBilling.lineLastFreeDay"), True),
            "已付至": local(field(row, "ufvBilling.paidThruDay"), True),
            "进场 / 卸船": local(field(row, "timestamps.timeIn")),
            "出场": local(field(row, "timestamps.timeOut")), "Hold 原文": hold or "无明细"}


def show(admin):
    import streamlit as st
    with st.container(border=True):
        st.subheader("休斯顿港 · 实时查柜")
        st.caption("Port Houston EVP ｜ 仅查本公司业务柜号。按柜号直查港口，不受台账筛选影响。")
        try:
            client = st.secrets.get("HOUSTON_CLIENT_ID", "")
            secret = st.secrets.get("HOUSTON_CLIENT_SECRET", "")
        except (FileNotFoundError, ValueError):
            client = secret = ""
        manual = not (client and secret)
        if manual and not admin:
            st.info("请管理员配置休斯顿港 API 凭据。")
            return
        with st.form("houston_lookup", clear_on_submit=manual):
            if manual:
                st.caption("管理员临时联调，提交后清空输入。长期使用请在 Secrets 设置 HOUSTON_CLIENT_ID 和 HOUSTON_CLIENT_SECRET。")
                client = st.text_input("Client ID", type="password", autocomplete="off")
                secret = st.text_input("Client Secret", type="password", autocomplete="off")
            number = st.text_input("休斯顿港柜号", max_chars=20, placeholder="4 位字母 + 7 位数字")
            submit = st.form_submit_button("实时查询港口状态", type="primary")
        if not submit:
            return
        if not client.strip() or not secret.strip():
            st.warning("请填写港口认证信息。")
            return
        try:
            with st.spinner("正在查询 Port Houston…"):
                rows, paging = lookup(number, client.strip(), secret.strip())
        except LookupFailure as exc:
            st.warning(str(exc))
            return
        except Exception:
            st.error("本次港口查询失败，请联系管理员。")
            return
        if not rows:
            st.info("港口未返回匹配记录，请核对柜号、码头及账号范围。")
            return
        st.caption(datetime.now(CT).strftime("查询时间 %Y-%m-%d %H:%M:%S %Z") + " · 休斯顿当地时间")
        if len(rows) > 1 or paging:
            st.warning("请按航次和进场时间核对记录。如有分页，仅展示首批结果。")
        for row in rows:
            info = summary(row)
            st.text(row["unitId"] + "  ·  " + info.pop("提柜判断"))
            st.table([{"港口字段": k, "返回结果": str(v)} for k, v in info.items()])
        st.caption("航司和海关限制按 Hold 原文识别。未见限制不等于正式放行；可提仍需核实预约。")
