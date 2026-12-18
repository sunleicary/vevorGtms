import pandas as pd

ALIASES = {
    "海关进口查验": ("海关进口查验", "是否海关进口查验", "是否进口查验"),
    "进口查验日期": ("进口查验日期", "进口查验完成日期"),
    "清关完成时间": ("清关完成时间", "清关完成日期"),
    "DO发送日期": ("DO发送日期", "DO发送时间", "发送DO日期", "发送DO时间"),
}


def header_map(columns):
    keys = {"".join(c.split()).upper(): c for c in columns}
    return {field: next((keys[k] for k in names if k in keys), None)
            for field, names in ALIASES.items()}


def clearance_masks(frame, discharged):
    missing = [k for k in ALIASES if k not in frame or
               (len(frame) and frame[k].isna().all())]
    def clean(k):
        s = frame.get(k, pd.Series("", index=frame.index))
        return s.fillna("").astype(str).str.strip().str.lower().replace(
            ["-", "--", "/", "nan", "none", "null", "nat", "n/a"], "")
    flag = clean("海关进口查验")
    no = flag.isin(["", "否", "无", "未查验", "不查验", "无需查验", "0", "0.0", "false", "no", "n"])
    yes = ~no & ~flag.isin(["未知", "待确认", "待核实", "不详"])
    pending = discharged & clean("清关完成时间").eq("")
    exam = pending & yes & clean("进口查验日期").eq("") & clean("DO发送日期").eq("")
    normal = pending & no
    if "海关进口查验" in missing or "清关完成时间" in missing:
        normal = None
    return (None if missing else exam, normal), missing
