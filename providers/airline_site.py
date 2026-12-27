#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""航司官网 —— providers/airline_site.py（九元/首都/春秋/祥鹏，扩展采集）。

官网搜索接口挂在浏览器指纹后，脚本直连拿不到数据 → 读扩展采集的 capture
（tools/.ticket_samples/extension/，一家一个 tag）；mode=browser 只留证。
prices_are 由 capture 声明（bare 补机建燃油 / gross 已含税）。
默认不采集（仅按需触发，触发前先向用户说明）。采集步骤见 references/airline_site.md。
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date as _date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import capture, config, normalize as nz, taxes          # noqa: E402
from providers.base import (                                      # noqa: E402
    NEEDS_CAPTURE, OK, Offer, ProviderResult, Query, run_standalone,
)
from providers.browser_provider import BrowserProbeProvider       # noqa: E402

MODE_EXTENSION = "extension"
MODE_BROWSER = "browser"

# 登记表：改这里就能加/停一家。tag 同时是 capture 文件名后缀。
#   url        首页（人工采样的起点）
#   search_url 结果页模板（{} 依次填 dep_iata / arr_iata / date）——能 URL 直达就别填表
#   verify     2026-12-12 复核状态
AIRLINES: dict[str, dict] = {
    "9air": {
        "name": "九元航空", "label": "九元", "iata": "AQ",
        "url": "https://www.9air.com/zh-CN/book/booking",
        "search_url": "",
        "prices_are": "bare", "login": False,
        "verify": "✅ 12-20 实采 AQ1115 ¥479（无 URL 参数，只能 UI 填表+点日历）",
        "note": "PC 站忽略 URL 参数；book/booking 偶发卡 loading 遮罩，改从首页 /zh-CN/ 查询更稳",
    },
    "jd": {
        "name": "首都航空", "label": "首都", "iata": "JD",
        "url": "https://www.jdair.net/",
        "search_url": ("https://www.jdair.net/micro/main/flight/search?type=ONEWAY"
                       "&isInternational=false&ADT=1&depCode={}&arrCode={}"
                       "&depType=city&arrType=city&depDate={}"),
        "prices_are": "bare", "login": False,
        "verify": "✅ 12-20 实采 4 班（JD5161 ¥342；HU7251 490+200=690 与 OTA 一致，裸价成立）",
        "note": "海航系准低成本；广州线常出最低价（JD5161 曾 ¥560，比九元低）",
    },
    "9c": {
        "name": "春秋航空", "label": "春秋", "iata": "9C",
        "url": "https://www.ch.com/",
        "search_url": "https://flights.ch.com/{}-{}.html?FDate={}&SType=0&MType=0",
        "prices_are": "gross", "login": False,
        "verify": "✅ 实采：广州-成都在售日期全空（12-20「已售完」），本航线无可售运价",
        "note": "结果页纯 URL 直达最省事；促销页脚注称展示价已含机建燃油，故记 gross",
    },
    "8l": {
        "name": "祥鹏航空", "label": "祥鹏", "iata": "8L",
        "url": "https://www.luckyair.net/",
        "search_url": ("https://www.luckyair.net/micro/main/flight/search?type=ONEWAY"
                       "&isInternational=false&ADT=1&depCode={}&arrCode={}"
                       "&depType=city&arrType=city&depDate={}"),
        "prices_are": "bare", "login": False,
        "verify": "✅ 12-20 实采：直飞 4 班（JD5161 ¥470 / HU7151 ¥560 / HU7251 ¥490 / HU7351 ¥730；另有 8L 联程 3 条未计）",
        "note": "与首都同一套前端、共享海航库存；同一航班可能在两家官网都有，取低即可（JD5161 首都 342 / 祥鹏 470）",
    },
}

DEFAULT_ENABLED = ["9air"]


def enabled_tags(conf: dict | None = None) -> list[str]:
    """config 里点了名的航司（空/未配 → 只留九元，避免默认多跑）。"""
    raw = (conf or config.provider_conf("airline_site")).get("airlines")
    if isinstance(raw, str):
        raw = [x.strip() for x in raw.split(",") if x.strip()]
    tags = [str(x).lower() for x in (raw or [])]
    tags = [t for t in tags if t in AIRLINES]
    return tags or list(DEFAULT_ENABLED)


def booking_url(tag: str) -> str:
    return (AIRLINES.get(tag) or {}).get("url", "")


def search_url(tag: str, q: Query) -> str:
    """结果页直达 URL（能直达就别填表、别点日历——少一次风控机会）。

    首都/祥鹏（海航系）和春秋都吃参数；九元不吃，返回空串。
    """
    tpl = (AIRLINES.get(tag) or {}).get("search_url") or ""
    if not tpl:
        return ""
    return tpl.format(nz.city_iata(q.from_city), nz.city_iata(q.to_city), q.dep_date)


def h5_url(tag: str, q: Query) -> str:
    """部分航司的 H5 站吃 URL 参数——贴进浏览器能直接落到列表页，省掉填表。"""
    if tag != "9air":
        return ""
    d0 = _date.fromisoformat(q.dep_date)
    date_obj = {"deptDate": q.dep_date, "destDate": (d0 + timedelta(days=1)).isoformat()}
    frm, to = nz.city_iata(q.from_city), nz.city_iata(q.to_city)

    def city_obj(code: str, name: str) -> dict:
        return {"code": code, "name": name, "type": "CITY", "inter": False,
                "hot": "99999", "namePinyin": "",
                "allAirportList": [{"airportCode": code, "airportName": ""}]}

    return ("https://m.9air.com/pagesTicket/pagesBuyTicket/main/index?channelNo=H5M"
            "&Date=" + json.dumps(date_obj, separators=(",", ":"), ensure_ascii=False) +
            "&city=" + json.dumps({"deptApt": city_obj(frm, q.from_city),
                                   "destApt": city_obj(to, q.to_city),
                                   "deptAptS": {"type": ""}, "destAptS": {"type": ""}},
                                  ensure_ascii=False, separators=(",", ":")) +
            "&couponInfo=null")


def _duration(dep: str, arr: str) -> int:
    try:
        d = int(dep[:2]) * 60 + int(dep[3:5])
        a = int(arr[:2]) * 60 + int(arr[3:5])
    except Exception:
        return 0
    return (a + 24 * 60 - d) if a < d else (a - d)


def _collapse_cross_site(offers: list, warns: list) -> list:
    """同一航班号在两家官网都卖出时保留最低价那家。

    海航系（首都/祥鹏）共享库存，同一班可能两家都报价且价不同
    （实测 JD5161：首都 ¥342 / 祥鹏 ¥470）。留着两条会让矩阵出现重复行，
    这里按 (航班号, 起飞时刻) 取低，并把跨站价差写进 warnings 留痕。
    """
    groups: dict[tuple, list] = {}
    for o in offers:
        groups.setdefault((o.code, o.dep_time), []).append(o)
    out = []
    for key, group in groups.items():
        group.sort(key=lambda x: (x.price if x.price is not None else 1e9))
        keep = group[0]
        if len(group) > 1:
            others = "、".join(
                "%s ¥%d" % ((x.extra or {}).get("airline_name") or "?",
                            int(x.price or 0)) for x in group[1:])
            keep.extra = dict(keep.extra or {})
            keep.extra["cross_site"] = others
            lo, hi = keep.price or 0, max((x.price or 0) for x in group)
            if hi > lo * 1.02:
                warns.append("%s 跨站价差：%s 取低 ¥%d（另一家 %s）"
                             % (keep.code, (keep.extra or {}).get("airline_name") or "?",
                                int(lo), others))
        out.append(keep)
    return out


class AirlineSiteProvider(BrowserProbeProvider):
    """默认读扩展采集（按航司 tag 聚合）；`mode=browser` 只用于留「还拦不拦」的证据。"""

    name = "airline_site"
    label = "航司官网"
    kind = "flight"
    requires_login = False
    enabled = True

    def urls(self, q: Query) -> list[str]:
        return [booking_url(t) for t in enabled_tags()]

    def _mode(self) -> str:
        m = str(config.provider_conf(self.name).get("mode") or MODE_EXTENSION).lower()
        return m if m in (MODE_EXTENSION, MODE_BROWSER) else MODE_EXTENSION

    def fetch(self, q: Query) -> ProviderResult:
        if self._mode() == MODE_BROWSER:
            return super().fetch(q)
        return self._fetch_from_captures(q)

    # ---------- 多家航司聚合读盘 ----------
    def _fetch_from_captures(self, q: Query) -> ProviderResult:
        c = config.provider_conf(self.name)
        ttl = c.get("capture_ttl_min")
        tags = enabled_tags(c)
        got_list = capture.load_all(self.name, q.from_city, q.to_city, q.dep_date,
                                    ttl, tags=tags)

        offers, warns, missing, per_airline = [], [], [], {}
        tax = taxes.estimate(q.from_city, q.to_city, 1)

        for got in got_list:
            tag = got["tag"]
            meta = AIRLINES.get(tag) or {"name": tag, "label": tag}
            entry = {"airline": tag, "name": meta["name"], "capture": str(got["path"] or ""),
                     "age_min": got["age_min"], "status": "missing", "rows": 0}
            per_airline[tag] = entry

            if not got["found"] or not got["data"]:
                missing.append("%s（%s%s）" % (
                    meta["label"], got["reason"] or "无采集",
                    "；" + meta["verify"] if meta.get("verify") else ""))
                continue
            if got["stale"]:
                entry["status"] = "stale"
                missing.append("%s（%s）" % (meta["label"], got["reason"]))
                continue

            data = got["data"]
            try:
                for x in capture.validate(data):
                    warns.append("%s：%s" % (meta["label"], x))
            except ValueError as e:
                entry["status"] = "invalid"
                missing.append("%s（采集文件不合法：%s）" % (meta["label"], str(e)[:60]))
                continue

            gross = str(data.get("prices_are")) == "gross"
            base_url = data.get("page_url") or booking_url(tag)
            n_rows = 0
            for r in data.get("rows") or []:
                bare = nz.money(r.get("price"))
                if bare is None:
                    continue
                if nz.seats_available(r.get("seats_left")) is False:
                    warns.append("%s：剔除 %s 无票报价" % (meta["label"], r.get("code") or "?"))
                    continue
                if not nz.is_econ_cabin(r.get("seat_class")):
                    warns.append("%s：剔除 %s 非经济舱报价（%s）"
                                 % (meta["label"], r.get("code") or "?", r.get("seat_class")))
                    continue
                n_rows += 1
                offers.append(Offer(
                    provider=self.name, kind="flight", date=q.dep_date,
                    code=str(r.get("code") or "").upper(),
                    carrier=nz.carrier_norm(r.get("carrier") or meta["name"]),
                    dep_city=q.from_city, arr_city=q.to_city,
                    dep_time=str(r.get("dep") or ""), arr_time=str(r.get("arr") or ""),
                    dep_point=nz.short_point(r.get("dep_point") or ""),
                    arr_point=nz.short_point(r.get("arr_point") or ""),
                    duration_min=_duration(str(r.get("dep") or ""), str(r.get("arr") or "")),
                    price=(bare if gross else round(bare + tax["total"], 2)),
                    price_note="官网已含税" if gross else "官网票价 +机建燃油(估)",
                    seat_class=r.get("seat_class") or "经济舱",
                    seats_left=nz.seats_text(r.get("seats_left")),
                    baggage=r.get("baggage") or "",
                    refund=r.get("refund") or "",
                    deep_link=base_url,
                    raw_price=str(r.get("price")),
                    extra={"airline": tag, "airline_name": meta["name"],
                           "bare_price": bare, "tax": 0 if gross else tax["total"],
                           "tax_detail": tax, "capture_ref": entry["capture"],
                           "captured_at": data.get("captured_at") or "",
                           "coverage": data.get("coverage") or {},
                           "source": "airline_official",
                           "price_basis": "官网列表（%s）" % ("含税" if gross else "裸价")},
                ))
            entry["status"] = "ok"
            entry["rows"] = n_rows
            entry["captured_at"] = data.get("captured_at") or ""

        inv = {"type": "extension", "airlines": per_airline,
               "collect_urls": {t: booking_url(t) for t in tags},
               "h5_urls": {t: h5_url(t, q) for t in tags if h5_url(t, q)},
               "search_urls": {t: search_url(t, q) for t in tags if search_url(t, q)}}

        offers = _collapse_cross_site(offers, warns)

        if not offers:
            detail = "默认不采集（可按需触发）；已登记 %d 家官网，均无可用采集：%s" % (
                len(tags), "；".join(missing)[:140] or "无")
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind,
                status=NEEDS_CAPTURE, status_detail=detail,
                warnings=["航司官网默认不采集；如需官网比价可触发采集（触发前会先向用户说明）："
                          "扩展打开官网 → 填城市/日期 → 查询 → 读行 → "
                          "`tools/capture_write.py --provider airline_site --airline <tag>` 落盘",
                          "逐家步骤见 references/airline_site.md；缺：%s"
                          % ("、".join(missing)[:120] or "无")],
                invocation=inv)

        if missing:
            warns.append("未参与本次比价：%s" % "；".join(missing)[:140])

        self._env = {"engine": "Edge(extension)", "backend": "extension", "headless": False,
                     "airlines": {t: (per_airline.get(t, {}).get("status") or "missing")
                                  for t in tags},
                     "rows": len(offers)}
        self._refs = {"raw_ref": ",".join(v.get("capture") or ""
                                          for v in per_airline.values() if v.get("capture")),
                      "screenshot_ref": ""}
        return ProviderResult(
            provider=self.name, label=self.label, kind=self.kind, status=OK,
            offers=nz.dedupe(self.stamp(offers)), warnings=warns, invocation=inv)


def _print_urls(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m providers.airline_site --url")
    ap.add_argument("--airline", default="", help="只出这一家（tag，如 jd/9c/eu/8l/9air）")
    ap.add_argument("--h5", action="store_true", help="出吃 URL 参数的 H5 版（若有）")
    ap.add_argument("--search", action="store_true", help="出结果页直达 URL（优先用这个）")
    ap.add_argument("--from", dest="frm", default="广州")
    ap.add_argument("--to", default="成都")
    ap.add_argument("--date", default=_date.today().isoformat())
    a = ap.parse_args(argv)
    tags = [a.airline.lower()] if a.airline else enabled_tags()
    q = Query(from_city=a.frm, to_city=a.to, dep_date=a.date)
    for t in tags:
        if t not in AIRLINES:
            print("未知航司：%s（可选 %s）" % (t, "/".join(AIRLINES)))
            continue
        if a.search:
            url = search_url(t, q)
            print("%-5s %-6s %s" % (t, AIRLINES[t]["label"],
                                    url or "（该家不吃参数，只能 UI 填表）"))
            continue
        url = h5_url(t, q) if a.h5 else booking_url(t)
        print("%-5s %-6s %s" % (t, AIRLINES[t]["label"], url or "（该家无 H5 直链）"))
    return 0


def _print_list() -> int:
    enabled = set(enabled_tags())
    print("%-6s %-10s %-4s %-6s %-6s %s" % ("tag", "航司", "IATA", "启用", "参数直达", "入口"))
    for t, m in AIRLINES.items():
        print("%-6s %-10s %-4s %-6s %-6s %s"
              % (t, m["name"], m.get("iata", ""), "是" if t in enabled else "否",
                 "是" if m.get("search_url") else "否", m["url"]))
    print("\n复核状态：")
    for t, m in AIRLINES.items():
        print("  %-5s %s" % (t, m.get("verify") or "-"))
    print("\n启用列表由 config.json > providers.airline_site.airlines 控制")
    return 0


if __name__ == "__main__":
    if "--list" in sys.argv:
        sys.exit(_print_list())
    if "--url" in sys.argv:
        sys.exit(_print_urls([x for x in sys.argv[1:] if x != "--url"]))
    sys.exit(run_standalone(AirlineSiteProvider()))
