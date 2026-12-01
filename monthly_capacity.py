"""Monthly US drayage capacity, allocation targets, and DO execution."""
from contextlib import closing
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import json

from db_backend import connect


REGIONS = {
    "NY": "新泽西 NJ", "LA": "洛杉矶 LA/LB", "ATL": "亚特兰大 ATL",
    "HOU": "休斯顿 HOU", "CHI": "芝加哥 CHI", "SAV": "萨凡纳 SAV",
}
ACTIVE_DO = ("已分配待确认", "供应商已确认")


def whole_number(value, label, maximum=None, scale=1):
    if value is None or str(value) in ("", "nan", "<NA>"):
        return None
    try:
        number = Decimal(str(value)) * scale
        if number.is_finite() and number == number.to_integral_value():
            if number >= 0 and (maximum is None or number <= maximum):
                return int(number)
    except InvalidOperation:
        pass
    raise ValueError(f"{label}填写无效，请检查范围与小数位。")


def allocation(demand, rules):
    """Return deterministic whole-container targets when shares total 100%."""
    if demand is None or sum(share or 0 for _, share in rules.values()) != 10000:
        return {}
    parts = {name: divmod(demand * (share or 0), 10000)
             for name, (_, share) in rules.items()}
    targets = {name: count for name, (count, _) in parts.items()}
    remaining = demand - sum(targets.values())
    ranked = sorted(parts, key=lambda name: (-parts[name][1], name))
    for name in ranked[:remaining]:
        targets[name] += 1
    return targets


def plan_issues(demands, rules):
    errors, excess = [], []
    for code in REGIONS:
        demand = demands.get(code)
        entries = rules.get(code, {})
        if demand is None:
            errors.append(f"{code} 请填写月需求；无需求填 0。")
        if demand and sum(share or 0 for _, share in entries.values()) != 10000:
            errors.append(f"{code} 目标占比须合计 100%。")
        for name, (capacity, share) in entries.items():
            if share and capacity is None:
                errors.append(f"{code} · {name} 请填写承诺产能。")
        for name, target in allocation(demand, entries).items():
            capacity = entries[name][0]
            if capacity is not None and target > capacity:
                excess.append(f"{code} · {name} 超承诺 {target - capacity} 柜")
    return errors, excess


def plan_connection(db):
    conn = connect(db)
    conn.execute("""CREATE TABLE IF NOT EXISTS gtms_us_monthly_capacity (
        month TEXT NOT NULL, revision INTEGER NOT NULL, status TEXT NOT NULL,
        payload TEXT NOT NULL, updated_by TEXT NOT NULL, updated_at TEXT NOT NULL,
        PRIMARY KEY (month, revision)
    )""")
    return conn


def load_plan(db, month, enabled_only=False):
    status = "AND status='已启用'" if enabled_only else ""
    with closing(plan_connection(db)) as conn:
        row = conn.execute(f"""SELECT * FROM gtms_us_monthly_capacity
            WHERE month=? {status} ORDER BY revision DESC LIMIT 1""", (month,)).fetchone()
        return dict(row) if row else None


def plan_history(db, month):
    with closing(plan_connection(db)) as conn:
        return [dict(row) for row in conn.execute(
            "SELECT * FROM gtms_us_monthly_capacity WHERE month=? ORDER BY revision DESC", (month,))]


def save_plan(db, month, expected, enabled, demands, rules, note, username):
    errors, excess = plan_issues(demands, rules)
    if enabled and (errors or (excess and not note.strip())):
        raise ValueError("；".join(errors or ["超承诺时请填写缺口处理说明。"]))
    payload = json.dumps(dict(demands=demands, rules=rules, note=note.strip()), ensure_ascii=False)
    with closing(plan_connection(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        latest = conn.execute("SELECT MAX(revision) FROM gtms_us_monthly_capacity WHERE month=?",
                              (month,)).fetchone()[0] or 0
        if latest != expected:
            raise ValueError("当前月份已被其他操作更新，请重新加载后再编辑。")
        conn.execute("INSERT INTO gtms_us_monthly_capacity VALUES (?,?,?,?,?,?)",
                     (month, latest + 1, "已启用" if enabled else "草稿", payload,
                      username, datetime.now(timezone.utc).isoformat()))


def execution(db, containers):
    from postport_do_assignment import read_assignments

    orders = dict(zip(containers["排柜单号"], containers["区域"]))
    codes = {name: code for code, name in REGIONS.items()}
    rows = []
    for order, assignment in read_assignments(db).items():
        code = codes.get(orders.get(order))
        if code and assignment["status"] in ACTIVE_DO:
            rows.append({"区域": code, "供应商": assignment["supplier_name"],
                         "排柜单号": order, "计划提柜日": assignment["planned_pickup"],
                         "DO状态": assignment["status"]})
    return rows


def execution_rows(code, month, demand, rules, actual):
    targets = allocation(demand, rules)
    matching = [row for row in actual if row["区域"] == code
                and row["计划提柜日"].startswith(month + "-")]
    suppliers = sorted(set(rules) | {row["供应商"] for row in matching})
    result = []
    for name in suppliers:
        cap, share = rules.get(name, (None, None))
        assigned = sum(row["供应商"] == name for row in matching)
        confirmed = sum(row["供应商"] == name and row["DO状态"] == "供应商已确认"
                        for row in matching)
        target = targets.get(name)
        result.append({"供应商": name, "承诺产能": cap,
                       "目标占比 %": share / 100 if share is not None else None,
                       "目标柜量": target,
                       "目标超承诺": max(0, target - cap) if target is not None and cap is not None else None,
                       "已分配 DO": assigned, "已确认 DO": confirmed,
                       "实际分单占比 %": round(assigned / len(matching) * 100, 2) if matching else None,
                       "承诺余量": cap - assigned if cap is not None else None})
    return result


def show_monthly_capacity(db, user, containers):
    import pandas as pd
    import streamlit as st
    from auth import is_admin

    st.title("美国六大区域月度产能与分单计划")
    st.caption("NY 沿用美国工作台的新泽西 NJ 口径。实际分单按 DO 计划提柜月统计，待确认与已确认计入已分配。")
    selected = st.date_input("计划月份（所选日期所在月）", date.today().replace(day=1),
                             key="capacity_month")
    month = selected.strftime("%Y-%m")
    latest = load_plan(db, month)
    active = load_plan(db, month, enabled_only=True)
    expected = latest["revision"] if latest else 0
    key = f"capacity_{month}_{expected}"
    edit, run, history = st.tabs(["月度配置", "分单执行", "版本记录"])
    actual = execution(db, containers)
    with edit:
        if latest:
            st.caption(f"最新版本 v{expected} · {latest['status']} · {latest['updated_by']} · {latest['updated_at']}")
        can_edit = is_admin(user) or user.get("role") == "港后运营人员"
        previous = (selected.replace(day=1) - pd.Timedelta(days=1)).strftime("%Y-%m")
        copy_previous = can_edit and st.checkbox("以此前一个月的计划为配置起点", key=key + "_copy")
        source = load_plan(db, previous) if copy_previous else latest
        data = json.loads(source["payload"]) if source else {}
        demands = data.get("demands", {})
        rules = data.get("rules", {})
        if copy_previous and not source:
            st.info("上月没有已保存的计划。")
        if can_edit:
            key += "_copy" if copy_previous else "_current"
            input_cols = st.columns(6)
            demands = {code: col.number_input(f"{code} 月需求", min_value=0, step=1,
                       value=demands.get(code), key=f"{key}_{code}")
                       for col, code in zip(input_cols, REGIONS)}
            suppliers = {name for entries in rules.values() for name in entries}
            suppliers.update(str(name).strip() for name in containers["港后拖车行"].dropna()
                             if str(name).strip())
            extra = st.text_input("新增供应商（多个名称用逗号分隔）", key=key + "_add")
            suppliers.update(name.strip() for name in extra.replace("，", ",").split(",") if name.strip())
            if suppliers:
                matrix = pd.DataFrame({"供应商": sorted(suppliers)})
                config = {}
                for code in REGIONS:
                    cap_label, share_label = f"{code} 产能", f"{code} 占比 %"
                    entries = rules.get(code, {})
                    matrix[cap_label] = pd.array([entries.get(name, (None, None))[0]
                                                 for name in matrix["供应商"]], dtype="Int64")
                    shares = [entries.get(name, (None, None))[1] for name in matrix["供应商"]]
                    matrix[share_label] = pd.array([share / 100 if share is not None else None
                                                   for share in shares], dtype="Float64")
                    config[cap_label] = st.column_config.NumberColumn(min_value=0, step=1)
                    config[share_label] = st.column_config.NumberColumn(min_value=0, max_value=100, step=0.01)
                edited = st.data_editor(matrix, disabled=["供应商"], column_config=config,
                                        hide_index=True, use_container_width=True, key=key + "_matrix")
                try:
                    rules = {}
                    for code in REGIONS:
                        entries = {}
                        for row in edited.to_dict("records"):
                            cap = whole_number(row[f"{code} 产能"], f"{code} 承诺产能")
                            share = whole_number(row[f"{code} 占比 %"], f"{code} 目标占比", 10000, 100)
                            if cap is not None or share is not None:
                                entries[row["供应商"]] = (cap, share)
                        rules[code] = entries
                except ValueError as exc:
                    st.error(str(exc))
                    rules = None
            else:
                st.info("请先添加供应商。")
        if rules is not None:
            if can_edit:
                note = st.text_area("缺口处理说明", value=data.get("note", ""), key=key + "_note")
            else:
                note = data.get("note", "")
            show_summary(month, demands, rules, actual)
            if can_edit:
                errors, excess = plan_issues(demands, rules)
                for issue in errors:
                    st.caption(issue)
                if excess:
                    st.warning("；".join(excess))
                left, right = st.columns(2)
                draft = left.button("保存草稿", key=key + "_draft")
                enable = right.button("启用计划", key=key + "_enable",
                                      disabled=bool(errors or (excess and not note.strip())))
                if draft or enable:
                    try:
                        save_plan(db, month, expected, enable, demands, rules, note, user["username"])
                    except ValueError as exc:
                        st.error(str(exc))
                    else:
                        st.session_state["capacity_saved"] = "月度计划已启用。" if enable else "月度草稿已保存。"
                        st.rerun()
        message = st.session_state.pop("capacity_saved", "")
        if message:
            st.success(message)
    with run:
        if active:
            st.caption(f"执行对照 · 已启用 v{active['revision']}")
            data = json.loads(active["payload"])
            show_summary(month, data["demands"], data["rules"], actual, details=True)
        else:
            st.info("本月尚未启用计划。")
            show_summary(month, {}, {}, actual, details=True)

    with history:
        versions = plan_history(db, month)
        if versions:
            version = st.selectbox("查看版本", versions,
                                   format_func=lambda row: f"v{row['revision']} · {row['status']} · {row['updated_by']} · {row['updated_at']}")
            data = json.loads(version["payload"])
            if data["note"]:
                st.write(data["note"])
            show_summary(month, data["demands"], data["rules"], [], key_suffix="history")
        else:
            st.info("本月暂无已保存的版本。")


def show_summary(month, demands, rules, actual, details=False, key_suffix=""):
    import pandas as pd
    import streamlit as st

    totals, supplier_rows = [], {}
    for code in REGIONS:
        demand, entries = demands.get(code), rules.get(code, {})
        rows = execution_rows(code, month, demand, entries, actual)
        supplier_rows[code] = rows
        capacities = sum(cap or 0 for cap, _ in entries.values())
        excess = [row["目标超承诺"] for row in rows if row["目标柜量"]]
        complete = allocation(demand, entries) and all(value is not None for value in excess)
        totals.append({"区域": code, "月需求": demand, "已填承诺产能": capacities,
                       "目标占比合计 %": sum(share or 0 for _, share in entries.values()) / 100,
                       "区域产能缺口": max(0, demand - capacities) if demand is not None else None,
                       "目标分单超承诺": sum(excess) if complete else None,
                       "已分配 DO": sum(row["已分配 DO"] for row in rows),
                       "已确认 DO": sum(row["已确认 DO"] for row in rows)})
    st.dataframe(pd.DataFrame(totals), use_container_width=True, hide_index=True)
    code = st.selectbox("供应商明细区域", list(REGIONS), key=f"capacity_detail_{month}_{details}_{key_suffix}")
    if supplier_rows[code]:
        st.dataframe(pd.DataFrame(supplier_rows[code]), use_container_width=True, hide_index=True)
    if details:
        pending = [row for row in actual if row["区域"] == code and not row["计划提柜日"]]
        matching = [row for row in actual if row["区域"] == code
                    and row["计划提柜日"].startswith(month + "-")]
        with st.expander(f"本月 DO 明细（{len(matching)} 柜）"):
            if matching:
                st.dataframe(pd.DataFrame(matching), use_container_width=True, hide_index=True)
        with st.expander(f"待排程 DO（{len(pending)} 柜，跨月）"):
            if pending:
                st.dataframe(pd.DataFrame(pending), use_container_width=True, hide_index=True)


def show_workbench_capacity(db, month, code, actual):
    import pandas as pd
    import streamlit as st

    active = load_plan(db, month, enabled_only=True)
    if active:
        data = json.loads(active["payload"])
        rows = execution_rows(code, month, data["demands"].get(code),
                              data["rules"].get(code, {}), actual)
        with st.expander(f"{month} 分单执行 · {code}"):
            if rows:
                st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
            else:
                st.info("此区域暂无供应商配置或当月 DO。")
