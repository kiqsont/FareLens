#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""字段归一：把各源的五花八门压成 Offer 里那几个字段（SPEC §3.1 的 offers「已归一化」）。

这里只做纯函数变换，不发请求、不读文件。
"""

from __future__ import annotations

import math
import re

# 城市 → IATA（只用于文件名与跨源对齐，查不到就用 UNK）
CITY_IATA = {
    "广州": "CAN", "深圳": "SZX", "珠海": "ZUH", "成都": "CTU", "重庆": "CKG",
    "北京": "BJS", "上海": "SHA", "杭州": "HGH", "南京": "NKG", "苏州": "SUZ",
    "武汉": "WUH", "长沙": "CSX", "西安": "SIA", "昆明": "KMG", "贵阳": "KWE",
    "南宁": "NNG", "桂林": "KWL", "海口": "HAK", "三亚": "SYX", "厦门": "XMN",
    "福州": "FOC", "泉州": "JJN", "南昌": "KHN", "合肥": "HFE", "济南": "TNA",
    "青岛": "TAO", "郑州": "CGO", "太原": "TYN", "石家庄": "SJW", "天津": "TSN",
    "沈阳": "SHE", "大连": "DLC", "长春": "CGQ", "哈尔滨": "HRB", "呼和浩特": "HET",
    "银川": "INC", "兰州": "LHW", "西宁": "XNN", "乌鲁木齐": "URC", "拉萨": "LXA",
    "丽江": "LJG", "大理": "DLU", "西双版纳": "JHG", "腾冲": "TCZ", "香格里拉": "DIG",
    "张家界": "DYG", "宜昌": "YIH", "洛阳": "LYA", "宁波": "NGB", "温州": "WNZ",
    "无锡": "WUX", "常州": "CZX", "徐州": "XUZ", "烟台": "YNT", "威海": "WEH",
    "汕头": "SWA", "湛江": "ZHA", "梅州": "MXZ", "北海": "BHY", "延安": "ENY",
}

# 城市 → 机场短名（多机场城市在报告里要标清是哪个）
CITY_AIRPORTS = {
    "广州": ["白云"], "成都": ["双流", "天府"], "北京": ["首都", "大兴"],
    "上海": ["虹桥", "浦东"], "重庆": ["江北"], "深圳": ["宝安"],
}

# 城市参考坐标（纬度, 经度）——只用于算航距 / 判断燃油档位，精度到几十公里足够
CITY_COORD = {
    "广州": (23.13, 113.26), "深圳": (22.55, 114.06), "珠海": (22.27, 113.58),
    "成都": (30.66, 104.07), "重庆": (29.56, 106.55), "北京": (39.90, 116.41),
    "上海": (31.23, 121.47), "杭州": (30.27, 120.15), "南京": (32.06, 118.80),
    "苏州": (31.30, 120.58), "武汉": (30.59, 114.31), "长沙": (28.23, 112.94),
    "西安": (34.34, 108.94), "昆明": (25.04, 102.72), "贵阳": (26.65, 106.63),
    "南宁": (22.82, 108.37), "桂林": (25.27, 110.29), "海口": (20.04, 110.34),
    "三亚": (18.25, 109.51), "厦门": (24.48, 118.09), "福州": (26.07, 119.30),
    "泉州": (24.87, 118.68), "南昌": (28.68, 115.86), "合肥": (31.86, 117.28),
    "济南": (36.65, 117.12), "青岛": (36.07, 120.38), "郑州": (34.75, 113.62),
    "太原": (37.87, 112.55), "石家庄": (38.04, 114.51), "天津": (39.08, 117.20),
    "沈阳": (41.80, 123.43), "大连": (38.91, 121.61), "长春": (43.88, 125.32),
    "哈尔滨": (45.80, 126.53), "呼和浩特": (40.84, 111.75), "银川": (38.49, 106.23),
    "兰州": (36.06, 103.83), "西宁": (36.62, 101.78), "乌鲁木齐": (43.83, 87.62),
    "拉萨": (29.65, 91.14), "丽江": (26.87, 100.23), "大理": (25.61, 100.27),
    "西双版纳": (22.01, 100.80), "腾冲": (25.03, 98.49), "香格里拉": (27.83, 99.70),
    "张家界": (29.12, 110.48), "宜昌": (30.69, 111.29), "洛阳": (34.62, 112.45),
    "宁波": (29.87, 121.55), "温州": (27.99, 120.70), "无锡": (31.49, 120.31),
    "常州": (31.81, 119.97), "徐州": (34.26, 117.18), "烟台": (37.46, 121.45),
    "威海": (37.51, 122.12), "汕头": (23.35, 116.68), "湛江": (21.27, 110.36),
    "梅州": (24.30, 116.12), "北海": (21.48, 109.12), "延安": (36.59, 109.49),
}


# 机场所在城市的另一种写法 → 坐标表用名（平台常回「迪庆」而不是「香格里拉」，
# 认不出来就会落到「未知航距按最远档估」，中转票税费凭空多算 70 元）
CITY_ALIAS = {
    "迪庆": "香格里拉", "迪庆藏族自治州": "香格里拉", "中甸": "香格里拉",
    "双流": "成都", "天府": "成都", "长水": "昆明", "江北": "重庆",
    "三义": "丽江", "嘎洒": "西双版纳",
}


def _canon(name: str) -> str:
    n = (name or "").strip()
    return CITY_ALIAS.get(n, n)


def distance_km(a: str, b: str) -> float | None:
    """两城大圆距离（km）。任一城缺坐标就返回 None —— 让调用方去兜底，不猜。"""
    a, b = _canon(a), _canon(b)
    ca = CITY_COORD.get((a or "").strip())
    cb = CITY_COORD.get((b or "").strip())
    if not ca or not cb:
        for k, v in CITY_COORD.items():
            ca = ca or (v if (a or "").strip() and (k in a or a in k) else None)
            cb = cb or (v if (b or "").strip() and (k in b or b in k) else None)
    if not ca or not cb:
        return None
    lat1, lon1, lat2, lon2 = map(math.radians, (ca[0], ca[1], cb[0], cb[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))

# 同城多机场时，报告里优先提示「全城所有机场」
MULTI_AIRPORT_HINT = {"广州": "白云 T1/T2/T3", "北京": "首都+大兴", "上海": "虹桥+浦东",
                      "成都": "双流+天府", "重庆": "江北"}


def city_iata(name: str) -> str:
    n = _canon(name)
    if not n:
        return "UNK"
    if n in CITY_IATA:
        return CITY_IATA[n]
    for k, v in CITY_IATA.items():
        if k in n or n in k:
            return v
    return "UNK"


def hm(value: str, fallback: str = "") -> str:
    """'06:37' / '6:37' / '2026-12-20 06:37:00' → '06:37'。"""
    if not value:
        return fallback
    m = re.search(r"(\d{1,2}):(\d{2})", str(value))
    if not m:
        return fallback
    return "%02d:%s" % (int(m.group(1)) % 24, m.group(2))


def duration_min(value) -> int:
    """'135'（分钟）/ '07:32' / '2h20' / 135 → 分钟。"""
    if value is None or value == "":
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip()
    if s.isdigit():
        return int(s)
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    total = 0
    h = re.search(r"(\d+)\s*(?:h|小时)", s)
    mm = re.search(r"(\d+)\s*(?:m|分钟|分)", s)
    if h:
        total += int(h.group(1)) * 60
    if mm:
        total += int(mm.group(1))
    return total


def money(value, default: float | None = None) -> float | None:
    """'¥619.0' / '619' / '18700'（角） / 619.0 → 元。'6xx' 这类模糊价返回 None。"""
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s or "x" in s.lower() or s in {"-", "—"}:
        return default
    has_symbol = "¥" in s or "￥" in s or "元" in s
    m = re.search(r"(\d+(?:\.\d+)?)", s.replace(",", ""))
    if not m:
        return default
    num = float(m.group(1))
    # 12306 票价接口不带 ¥ 的席别是「角」（如 "9":"18700" = ¥1870）
    if not has_symbol and num >= 5000:
        num = num / 10.0
    return round(num, 2)


def seats_text(value: str) -> str:
    """余票串 → 报告用文案：无/有/数字/—。'*' 是未开售，不能当售罄。"""
    v = (value or "").strip()
    if v in ("", "--"):
        return "—"
    if v == "*":
        return "未开售"
    if v == "无":
        return "无"
    if v == "有":
        return "有"
    if v.isdigit():
        return v if int(v) > 0 else "无"
    return v


def seats_available(value) -> bool | None:
    """余票 → 能不能买。None = 未知（不拦），False = 无票（诱饵价，必须剔）。

    为什么要这个：OTA 列表的「¥XXX起」经常对应一条**已售罄**的销售政策
    （携程 H5 的 quantity=null、去哪儿展开后的某个供应商），
    取最低价时不剔掉，就会报出一个根本买不到的价。
    —— 这是 JiPiao 在 ctrip/qunar 两处都踩过的坑。

    '*' 是「未开售」，属于未知，不能当售罄处理（同 12306 的教训）。
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value > 0
    v = str(value).strip()
    if v in ("", "--", "—", "*"):
        return None
    if v in ("无", "售罄", "不可订", "订完"):
        return False
    if v.isdigit():
        return int(v) > 0
    return True          # 「有」/「票少」/「充足」等



def short_point(name: str, terminal: str = "") -> str:
    """'白云国际机场' + 'T3' → '白云T3'；'广州南' 原样。"""
    n = (name or "").strip()
    # 有些源把航站楼写在名字里（「白云国际机场T3」）：先拆出来，再统一拼
    m = re.search(r"(T\d)$", n)
    if m:
        terminal = terminal or m.group(1)
        n = n[:m.start()]
    n = re.sub(r"(国际)?机场$", "", n)
    n = re.sub(r"站$", "", n) if n.endswith("站") and len(n) > 2 else n
    t = (terminal or "").strip()
    if t and n:
        return "%s%s" % (n, t if t.upper().startswith("T") else "T" + t)
    return n


def carrier_norm(name: str) -> str:
    """'新海航|首都航空' → '首都航空'。"""
    if not name:
        return ""
    return re.split(r"[|｜]", name)[-1].strip()


def next_day_flag(dep: str, arr: str) -> str:
    """到达时刻早于出发时刻 → 判为次日到达，标 +1（不跨 24h 以上的长交路场景）。"""
    try:
        d = int(dep[:2]) * 60 + int(dep[3:5])
        a = int(arr[:2]) * 60 + int(arr[3:5])
    except Exception:
        return ""
    if d == 0 or a == 0:
        return ""
    return "+1" if a < d else ""


def dedupe(offers: list) -> list:
    """同平台同 code 同日期同价只留一条，避免解析重复。"""
    seen, out = set(), []
    for o in offers:
        key = (o.kind, o.date, o.code, o.dep_time, o.price)
        if key in seen:
            continue
        seen.add(key)
        out.append(o)
    return out


# 本 skill 只比经济舱：公务/头等/商务一律不进采样（用户 2026-12-12 要求）
NON_ECON_KEYWORDS = ("公务", "头等", "商务", "business", "first")


def is_econ_cabin(text: str | None) -> bool:
    """舱位是否为经济舱（含「超级经济舱」「明珠经济舱」这类，它们是经济舱子舱）。"""
    s = str(text or "").lower()
    if not s:
        return True
    if "经济" in str(text or ""):
        return True
    return not any(k.lower() in s for k in NON_ECON_KEYWORDS)


def econ_only(offers: list) -> list:
    """丢掉非经济舱的机票报价（火车票不受影响）。"""
    out = []
    for o in offers:
        if getattr(o, "kind", "") == "flight" and not is_econ_cabin(
                getattr(o, "seat_class", "") or (o.extra or {}).get("cabin")):
            continue
        out.append(o)
    return out


def price_gap_pct(a: float | None, b: float | None) -> float:
    """两源价差百分比；任一为空返回 0。"""
    if not a or not b:
        return 0.0
    return abs(a - b) / min(a, b) * 100.0
