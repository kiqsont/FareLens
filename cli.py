#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主流程：解析 → 调度 providers → 四块输出 → 业务历史 → HTML 报告。

对应 SPEC §1（触发与输入）、§4（输出四块）、§9.1（业务历史）、§10（降级）。
主流程**零平台知识**：只认 ProviderResult / Offer，里面没有任何 `if 平台 == X`。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import (browser_policy as bpolicy, capture, config, history,  # noqa: E402
                  normalize as nz, report_html, sampler, score, taxes)
from core.fmt import md_table, money_str                   # noqa: E402
from providers import registry                             # noqa: E402
from providers.base import STATUS_LABEL, Query             # noqa: E402

WEEK = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
CABIN_LABEL = {"economy": "经济舱"}          # 只比经济舱（用户 2026-12-12 要求去掉公务舱采样）


# ---------- §1 输入解析 ----------
def parse_date(raw: str, today: date | None = None) -> str:
    today = today or date.today()
    s = (raw or "").strip()
    if not s:
        raise SystemExit("必须给日期（--date 2026-12-20 / 明天 / 周五）")
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    m = re.fullmatch(r"(\d{1,2})[-/月](\d{1,2})日?", s)
    if m:
        d = date(today.year, int(m.group(1)), int(m.group(2)))
        if d < today:
            d = date(today.year + 1, int(m.group(1)), int(m.group(2)))
        return d.isoformat()
    rel = {"今天": 0, "今日": 0, "明天": 1, "明日": 1, "后天": 2, "大后天": 3}
    if s in rel:
        return (today + timedelta(days=rel[s])).isoformat()
    m = re.fullmatch(r"(?:下周)?(?:周|星期|礼拜)([一二三四五六日天])", s)
    if m:
        idx = "一二三四五六日".index(m.group(1).replace("天", "日"))
        delta = (idx - today.weekday()) % 7
        if delta == 0:
            delta = 0 if s.startswith("周") is False else 0
        if s.startswith("下周"):
            delta = (idx - today.weekday()) % 7 + 7
        return (today + timedelta(days=delta)).isoformat()
    raise SystemExit("日期「%s」看不懂，用 2026-12-20 / 明天 / 周五 这类写法" % raw)


def parse_query(args, cfg: dict) -> Query:
    d = cfg["defaults"]
    frm = (args.frm or d["from_city"]).strip()
    to = (args.to or "").strip()
    if not to:
        raise SystemExit("必须给目的地（--to 成都）")
    dep = parse_date(args.date)
    return Query(from_city=frm, to_city=to, dep_date=dep,
                 adults=args.adults or d["adults"], cabin=args.cabin or d["cabin"],
                 window=args.window if args.window is not None else d["window"],
                 lead_days=d.get("lead_days", 7),
                 calendar_days=args.calendar_days if args.calendar_days is not None
                 else d.get("calendar_days", 30))


# ---------- 四块装配（平台差异在这里已经被 Offer 抹平） ----------
def build_model(q: Query, results: list, cfg: dict) -> dict:
    tgt = q.dep_date
    flights, rails, cal, aggregates = [], [], [], {}
    dropped_cabin = 0
    for r in results:
        for o in r.offers:
            if o.kind == "calendar":
                cal.append(o)
            elif o.kind == "rail" and o.extra.get("aggregate"):
                aggregates.setdefault(o.date, {})["rail"] = o
            elif o.kind == "rail":
                rails.append(o)
            elif o.kind == "flight":
                # 只比经济舱：公务/头等/商务报价一律丢掉，不进任何块
                if not nz.is_econ_cabin(o.seat_class or (o.extra or {}).get("cabin")):
                    dropped_cabin += 1
                    continue
                flights.append(o)

    # 第一块 · 机票（逐航班，多源合并 —— 同航班不同平台并成一行才能比价）
    tgt_flights = [o for o in flights if o.date == tgt and o.price is not None]
    # 扩展采集来的报价常常只有航司+时刻（携程列表不显示航班号）：
    # 用「航司+起飞」贴到已有航班号上，否则同一班会被拆成两行，比价就失效了
    code_of = {}
    for o in tgt_flights:
        if o.code and o.dep_time:
            code_of.setdefault((nz.carrier_norm(o.carrier), o.dep_time), o.code)
    for o in tgt_flights:
        if not o.code:
            o.code = code_of.get((nz.carrier_norm(o.carrier), o.dep_time), "")
    groups: dict[str, list] = {}
    for o in tgt_flights:
        key = o.code or "%s@%s" % (nz.carrier_norm(o.carrier), o.dep_time)
        groups.setdefault(key, []).append(o)
    warn_pct = float(cfg.get("pricing", {}).get("cross_source_warn_pct", 5))
    flight_rows, cross_gaps = [], []
    for code, group in groups.items():
        best = min(group, key=lambda o: (o.price or 1e9, o.duration_min))
        by_prov = {}
        for o in group:
            if o.provider not in by_prov or (o.price or 1e9) < (by_prov[o.provider].price or 1e9):
                by_prov[o.provider] = o
        prices = {k: v.price for k, v in by_prov.items() if v.price is not None}
        lowest = min(prices, key=prices.get) if prices else ""
        labels = {r.provider: r.label for r in results}
        gap_txt, gap_val = "", 0.0
        if len(prices) >= 2:
            lo_v, hi_v = min(prices.values()), max(prices.values())
            gap_val = nz.price_gap_pct(hi_v, lo_v) if lo_v else 0.0
            if gap_val > warn_pct:
                # 差到 60% 以上基本不是「同产品不同价」，而是舱位/产品不同 → 单独提示核对
                extreme = gap_val > 60
                gap_txt = "⚠ %.0f%%%s" % (gap_val, "! " if extreme else "")
                cross_gaps.append("%s 多源差 %.1f%%（%s）%s" % (
                    code, gap_val,
                    " / ".join("%s %d" % (labels.get(k, k), round(v))
                               for k, v in sorted(prices.items(), key=lambda kv: kv[1])),
                    "→ 差太大，多半不是同一舱位/产品，下单前请以官方 App 核对"
                    if extreme else ""))
        def _field(attr: str) -> str:
            """行李/退改来自哪个平台就标哪个：不同源的规则不能混着说。"""
            for o in sorted(group, key=lambda x: (x.price if x.price is not None else 1e9)):
                v = getattr(o, attr, "")
                if v:
                    return "%s（%s）" % (v, labels.get(o.provider, o.provider))
            return "—"

        flight_rows.append({
            "航班": code if "@" not in code else "—",
            "航班匹配": ("航司+时刻" if "@" in code else "航班号"),
            "航司": best.carrier,
            "起飞→到达": "%s→%s" % (best.dep_time, best.arr_time),
            "机场/航站楼": ("%s→%s" % (best.dep_point, best.arr_point)
                            if (best.dep_point and best.arr_point) else "—"),
            "时长": score._hm(best.duration_min) if best.duration_min else "—",
            "裸价": money_str(best.extra.get("bare_price")) if best.extra.get("bare_price") else "—",
            "机建燃油": money_str(best.extra.get("tax")) if best.extra.get("tax") else "—",
            "机建燃油明细": (best.extra.get("tax_detail") or {}).get("basis", ""),
            "到手价": money_str(best.price),
            "飞猪": money_str(prices.get("fliggy")),
            "同程": money_str(prices.get("tongcheng")),
            "携程": money_str(prices.get("ctrip")),
            "去哪儿": money_str(prices.get("qunar")),
            "美团": money_str(prices.get("meituan")),
            "航司官网": money_str(prices.get("airline_site")),
            "最低渠道": labels.get(lowest, lowest) if lowest else "—",
            "价差": gap_txt,
            "退改": _field("refund"),
            "中转": best.transfer_city or "直达",
            "余座": best.seats_left or "—",
            "链接": best.deep_link,
            "价格口径": best.price_note or "—",
            "_offer": best,
            # 该航班各平台的到手价（provider -> price），供历史「各平台最低」用。
            # 不能用 _offer：一行只留胜出方，并列最低的平台会被漏计。
            "_by_provider": dict(prices),
        })
    flight_rows.sort(key=lambda x: (x["_offer"].price is None, x["_offer"].price or 0,
                                    x["_offer"].dep_time))

    # 第一块 · 火车票
    tgt_rails = sorted([o for o in rails if o.date == tgt],
                       key=lambda o: (o.price is None, o.price or 0, o.dep_time))
    rail_rows = [{
        "车次": o.code,
        "起→到": "%s %s→%s %s" % (o.dep_point, o.dep_time, o.arr_point, o.arr_time),
        "历时": score._hm(o.duration_min) if o.duration_min else "—",
        "12306 官方价": ("%s %s" % (o.seat_class, money_str(o.price))) if o.price else "未取到",
        "OTA 加价": "—",
        "余票": o.seats_left or "—",
        "席别价": "／".join("%s %s" % (k, money_str(v)) for k, v in
                          list(o.extra.get("seat_prices", {}).items())[:4]) or "—",
        "可订": "可订" if o.extra.get("bookable", True) else "不可订",
        "_offer": o,
    } for o in tgt_rails]

    # 第二块 2a · 未来低价日历（多源取当日最低，标注抽样）
    cal_by_day: dict[str, list] = {}
    for o in cal:
        if o.price is not None:
            cal_by_day.setdefault(o.date, []).append(o)
    label_of_provider = {p["provider"]: p["label"] for p in
                         [{"provider": r.provider, "label": r.label} for r in results]}
    calendar_series = [{"date": d, "price": min(x.price for x in v),
                        "sources": sorted({label_of_provider.get(x.provider, x.provider) for x in v}),
                        "sampled": any(x.extra.get("source") == "range-sample" for x in v)}
                       for d, v in sorted(cal_by_day.items())]

    # 第二块 2b · 同一天历史走势（近 N 天）
    hist_raw = history.recent_series(q.from_city, q.to_city, tgt, q.lead_days, basis="到手价")
    hist_series = hist_raw["series"]
    last = history.latest_for_dep_date(q.from_city, q.to_city, tgt)

    # 第三块 · 前后 N 天（无航班明细的日期用日历价兜底，并标明来源）
    cal_map = {x["date"]: x["price"] for x in calendar_series}
    days = q.dates()
    per_day = {}
    for d in days:
        fp = [o.price for o in flights if o.date == d and o.price is not None]
        rp_all = [o.price for o in rails if o.date == d and o.price is not None]
        rp_hsr = [o.price for o in rails if o.date == d and o.price is not None
                  and o.code[:1] in ("G", "D", "C")]
        rp = rp_hsr or rp_all
        agg = aggregates.get(d, {}).get("rail")
        if agg and agg.price is not None:
            rp.append(agg.price)
        has_rail = (agg.seats_left if agg else ("有" if rp else "—")) or "—"
        cal_fallback = None if fp else cal_map.get(d)
        per_day[d] = {
            "date": d,
            "flight_min": min(fp) if fp else cal_fallback,
            "flight_is_calendar": bool(cal_fallback),
            "rail_min": min(rp) if rp else None,
            "has_rail": has_rail,
            "not_on_sale": bool(agg and agg.extra.get("not_on_sale")),
            "flight_n": len(fp),
        }
    tgt_flight_min = per_day[tgt]["flight_min"]

    # 2b 的「对比上次」：只跟今天之前的记录比，小波动判持平（去抖，见 history.price_delta）
    alert_cfg = (cfg.get("pricing") or {}).get("alert") or {}
    delta = history.price_delta(
        q.from_city, q.to_city, tgt, tgt_flight_min,
        drop_min=float(alert_cfg.get("drop_min", 30)),
        rise_min=float(alert_cfg.get("rise_min", 50)))

    for d in days:
        row = per_day[d]
        for k in ("flight_min", "rail_min"):
            v = row[k]
            base = tgt_flight_min if k == "flight_min" else per_day[tgt]["rail_min"]
            row[k + "_delta"] = (v - base) if (v is not None and base is not None) else None

    # 第四块 · 结论
    pool = tgt_flights + tgt_rails
    best = score.pick(pool, cfg)
    window_prices = {d: per_day[d]["flight_min"] for d in days if per_day[d]["flight_min"]}
    advice = score.reschedule_advice(best.get("recommended"), window_prices, cfg)
    resched = {"text": advice, "date": "", "save": 0}
    rec0 = best.get("recommended")
    if rec0 is not None and rec0.price is not None:
        cheaper = [(d, p) for d, p in window_prices.items()
                   if p and d != tgt and p < rec0.price - 1]
        if cheaper:
            d, pr = min(cheaper, key=lambda kv: kv[1])
            resched.update({"date": d, "save": round(rec0.price - pr)})
    transfer_hint = _transfer_hint(tgt_flights, cfg)

    platforms = [{
        "provider": r.provider, "label": r.label, "kind": r.kind,
        "status": r.status, "status_label": STATUS_LABEL.get(r.status, r.status),
        "detail": " ".join(str(r.status_detail or "").split())[:120],
        "offers": len(r.offers), "elapsed_ms": r.elapsed_ms,
        "sample_path": r.sample_path, "warnings": r.warnings, "error": r.error,
    } for r in results]

    warnings = list(cross_gaps)
    for r in results:
        for w in r.warnings:
            if w not in warnings:
                warnings.append(w)
    if dropped_cabin:
        warnings.append("已剔除 %d 条公务/头等舱报价（本 skill 只比经济舱）" % dropped_cabin)
    gate = [p for p in platforms if p["status"] == "login_required"]
    throttled = [p for p in platforms if p["status"] == "blocked"]
    pending = [p for p in platforms if p["status"] == "needs_capture"]

    return {
        "query": q.to_dict(),
        "dep_date": tgt,
        "dep_weekday": WEEK[date.fromisoformat(tgt).weekday()],
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "routes": {
            "from": q.from_city, "to": q.to_city,
            "from_airports": nz.MULTI_AIRPORT_HINT.get(q.from_city, ""),
            "to_airports": nz.MULTI_AIRPORT_HINT.get(q.to_city, ""),
        },
        "block1": {"flights": flight_rows, "rails": rail_rows,
                   "flights_all_n": len(tgt_flights), "rails_all_n": len(tgt_rails)},
        "block2a": {"series": calendar_series,
                    "note": "抽样价格（已含机建+燃油估算），非全量；目标日以第一块单日精确查为准"},
        "block2b": {"series": hist_series, "last_entry": last, "delta": delta,
                    "source": "业务历史（tools/.ticket_history）",
                    "skipped": hist_raw["skipped"],
                    "note": (_note_2b(hist_series, hist_raw))},
        "block3": {"days": [per_day[d] for d in days], "target": tgt},
        "block4": {
            "recommended": best.get("recommended"), "cheapest": best.get("cheapest"),
            "fastest": best.get("fastest"), "reason": best.get("reason", ""),
            "reschedule": advice, "reschedule_save": resched["save"],
            "reschedule_date": resched["date"], "transfer_hint": transfer_hint,
            "window_prices": window_prices,
        },
        "platforms": platforms, "login_gate": gate, "throttled": throttled,
        "pending": pending,
        "warnings": warnings,
        "samples": [p["sample_path"] for p in platforms if p["sample_path"]],
    }


def _note_2b(series: list, raw: dict) -> str:
    if series:
        if raw.get("skipped"):
            return ("已排除 %d 条旧记录（裸价口径，与到手价不可比）"
                    % raw["skipped"])
        return ""
    if raw.get("skipped"):
        return ("历史里只有 %d 条旧记录，是裸价口径（不含机建燃油），与到手价不可比，已排除；"
                "从今天起积累 2 天以上才有可比走势" % raw["skipped"])
    return "历史不足（首次查询该出发日），需积累 2 天以上才有走势"


def _transfer_hint(flights: list, cfg: dict) -> str:
    """§5 中转轻量提示：只给 1 个中转点、每段只查一次（数据直接来自飞猪 --journey-type 2）。"""
    froms = [o for o in flights if o.transfer_city and o.price is not None]
    direct_min = min([o.price for o in flights if not o.transfer_city and o.price is not None],
                     default=None)
    if not froms:
        return "没有更划算的中转方案（飞猪未回中转仓位）"
    best = min(froms, key=lambda o: o.price)
    if direct_min is not None and best.price >= direct_min:
        return "中转 ¥%d 不比直飞 ¥%d 便宜，不推荐绕行" % (round(best.price), round(direct_min))
    segs = " → ".join("%s %s" % (s["code"], s["dep"]) for s in best.segments) or best.code
    tip = "经%s：%s = ¥%d" % (best.transfer_city, segs.replace(" → ", " ／ "), round(best.price))
    if direct_min is not None:
        tip += "，比直飞最低 ¥%d 便宜 ¥%d" % (round(direct_min), round(direct_min - best.price))
    tip += "（同票中转，时刻已由平台校验；未校验跨票自行衔接）"
    return tip


# ---------- 业务历史 ----------
def history_entry(q: Query, model: dict) -> dict:
    flights = [x["_offer"] for x in model["block1"]["flights"] if x.get("_offer")]
    rails = [x["_offer"] for x in model["block1"]["rails"] if x.get("_offer")]
    fmin = min([o for o in flights if o.price is not None],
               key=lambda o: o.price, default=None)
    hsr = [o for o in rails if o.price is not None and o.code[:1] in ("G", "D", "C")]
    rmin = min(hsr or [o for o in rails if o.price is not None],
               key=lambda o: o.price, default=None)

    # 各平台最低价：按 provider 归集（不再出现平台名分支逻辑，只做展示映射）
    # 从每行的 _by_provider 聚合，而不是只取 _offer —— 一行只留胜出方，
    # 并列最低的平台（如飞猪/去哪儿同为 ¥560）会被漏计，报价看起来偏高。
    label_of = {p["provider"]: p["label"] for p in model["platforms"]}
    plat: dict = {}
    for x in model["block1"]["flights"]:
        for prov, pr in (x.get("_by_provider") or {}).items():
            if pr is None:
                continue
            label = label_of.get(prov, prov)
            plat[label] = min(plat.get(label) or 1e9, pr)
    for p in model["platforms"]:
        if p["kind"] == "flight" and p["label"] not in plat:
            plat[p["label"]] = None
    rec = model["block4"]["recommended"]
    conclusion = ""
    if rec is not None:
        conclusion = "推荐 %s（%s %s→%s，¥%d，门到门约 %d 分钟）" % (
            rec.code or rec.seat_class, rec.dep_point, rec.dep_time, rec.arr_time,
            round(rec.price), score.door_to_door(rec))
        if model["block4"]["reason"]:
            conclusion += "；" + model["block4"]["reason"]
        if model["block4"]["reschedule"]:
            conclusion += "；" + model["block4"]["reschedule"]
    return {
        "from_city": q.from_city, "to_city": q.to_city,
        "query_time": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "dep_date": q.dep_date,
        "flight": {"price": fmin.price if fmin else None, "code": fmin.code if fmin else "",
                   "dep": fmin.dep_time if fmin else "", "arr": fmin.arr_time if fmin else "",
                   "transfer": ("中转" + fmin.transfer_city) if (fmin and fmin.transfer_city) else "",
                   "price_note": ("%s，税 %s" % (fmin.price_note, money_str(fmin.extra.get("tax"))))
                                 if (fmin and fmin.extra.get("tax")) else (fmin.price_note if fmin else ""),
                   "reason": "" if fmin else "飞猪没回目标日报价"},
        "rail": {"price": rmin.price if rmin else None, "code": rmin.code if rmin else "",
                 "seat": rmin.seat_class if rmin else "",
                 "reason": "" if rmin else "12306 未取到价（见采样记录）"},
        "platforms": {k: (None if v is None else v) for k, v in plat.items()},
        "window": {d["date"]: (d["flight_min"] or d["rail_min"]) for d in model["block3"]["days"]},
        "price_basis": "到手价（裸价+机建燃油估%s）" % (
            money_str(fmin.extra.get("tax")) if (fmin and fmin.extra.get("tax")) else "—"),
        "conclusion": conclusion or "本次没拿到可用报价（原因见平台状态表）",
    }


# ---------- 控制台输出 ----------
def print_blocks(model: dict, cfg_global: dict | None = None) -> None:
    cfg_global = cfg_global or config.load()
    r = model["routes"]
    print("## 出发日 %s（%s）　%s → %s" % (model["dep_date"], model["dep_weekday"], r["from"], r["to"]))
    if r["from_airports"] or r["to_airports"]:
        print("机场：%s %s｜%s %s" % (r["from"], r["from_airports"] or "—", r["to"], r["to_airports"] or "—"))
    print()

    print("### 第一块 · 目标日各家票价")
    if model["block1"]["flights"]:
        rows = [[x["航班"], x["航司"], x["起飞→到达"], x["机场/航站楼"], x["时长"],
                 x["飞猪"], x["同程"], x["携程"], x["去哪儿"], x["美团"], x["航司官网"],
                 x["最低渠道"], x["价差"], x["到手价"]]
                for x in model["block1"]["flights"][:24]]
        print(md_table(["航班", "航司", "起飞→到达", "机场/航站楼", "时长",
                        "飞猪", "同程", "携程", "去哪儿", "美团", "航司官网",
                        "最低渠道", "价差", "到手价(估)"],
                       rows))
        print("（裸价＝各平台列表「起」价；到手价＝裸价+机建燃油估算，最终以结算页为准"
              "；去哪儿详情页已确认不含机建燃油）")
    else:
        print("（机票：本次没拿到目标日报价，原因见末尾平台状态）")
    print()
    if model["block1"]["rails"]:
        rows = [[x["车次"], x["起→到"], x["历时"], x["12306 官方价"], x["OTA 加价"], x["余票"]]
                for x in model["block1"]["rails"][:20]]
        print(md_table(["车次", "起→到", "历时", "12306 官方价", "OTA 加价", "余票"], rows))
    else:
        print("（火车票：本次没拿到，原因见末尾平台状态）")
    print()

    print("### 第二块 · 价格波动")
    a = model["block2a"]["series"]
    if a:
        print("2a 未来低价日历（%d 天有价，抽样）：" % len(a))
        print(md_table(["日期", "最低价", "来源", "口径"],
                       [[x["date"][5:], money_str(x["price"]),
                         "+".join(x["sources"]), "抽样" if x["sampled"] else "日历"]
                        for x in a[:30]]))
    else:
        print("2a 未来低价日历：本次没拿到（飞猪抽样失败或日历平台未启用）")
    b = model["block2b"]
    if b["series"]:
        print("2b 同一出发日历史走势（%s，近 7 天）：%s"
              % (b["source"], " ／ ".join("%s %s" % (x["ts"][5:], money_str(x["price"]))
                                         for x in b["series"][-7:])))
    else:
        print("2b 同一出发日历史走势：%s" % b["note"])
    d = b.get("delta") or {}
    if d.get("text"):
        mark = {"drop": "▼", "rise": "▲"}.get(d.get("kind"), "·")
        print("   %s %s" % (mark, d["text"]))
    if (d.get("days") or 0) >= 2 and d.get("high") is not None:
        print("   近 %d 个查询日区间：最高 %s / 最低 %s"
              % (d["days"], money_str(d["high"]), money_str(d["low"])))
    if b["series"] and b.get("skipped"):
        print("（%s）" % b["note"])
    print()

    print("### 第三块 · 前后 %d 天的替代选择" % ((len(model["block3"]["days"]) - 1) // 2))
    rows = []
    for d in model["block3"]["days"]:
        mark = d["date"] == model["block3"]["target"]
        delta = d.get("flight_min_delta")
        delta_txt = "—" if delta is None else ("%+d" % round(delta)).replace("+", "+¥").replace("-", "−¥")
        fmin_txt = money_str(d["flight_min"]) + ("*" if d.get("flight_is_calendar") else "")
        rows.append([d["date"][5:] + (" ★" if mark else ""), fmin_txt,
                     money_str(d["rail_min"]), d["has_rail"] or "—", delta_txt])
    print(md_table(["日期", "机票最低", "火车最低", "火车有票", "机票差额"], rows))
    print("（*＝该日无航班明细，取低价日历的最低价，口径仍是到手价估算）")
    print()

    print("### 第四块 · 结论")
    b4 = model["block4"]
    rec = b4["recommended"]
    if rec:
        print("- 推荐：%s（%s %s→%s，¥%d，门到门约 %d 分钟）"
              % (rec.code or rec.seat_class, rec.dep_point, rec.dep_time, rec.arr_time,
                 round(rec.price), score.door_to_door(rec)))
        if b4["reason"]:
            print("- 为什么不是最便宜那班：%s" % b4["reason"])
        if b4["cheapest"]:
            c = b4["cheapest"]
            print("- 最省钱：%s ¥%d（门到门约 %d 分钟）"
                  % (c.code or c.seat_class, round(c.price), score.door_to_door(c)))
        if b4["fastest"]:
            f = b4["fastest"]
            print("- 最快：%s ¥%d（门到门约 %d 分钟）"
                  % (f.code or f.seat_class, round(f.price), score.door_to_door(f)))
    else:
        print("- 没有可用报价，不给假方案（原因见平台状态与采样记录）")
    if b4["reschedule"]:
        print("- 改期建议：%s" % b4["reschedule"])
    if b4["transfer_hint"]:
        print("- 中转提示：%s" % b4["transfer_hint"])
    print()

    print("### 平台状态（登录闸门 / 降级）")
    rows = [[p["label"], p["status_label"], str(p["offers"]), "%.1fs" % (p["elapsed_ms"] / 1000),
             (p["detail"] or p["error"] or "")[:50]] for p in model["platforms"]]
    print(md_table(["平台", "状态", "条数", "耗时", "说明"], rows))
    if model["login_gate"]:
        print("\n需要你登录 / 配置凭据的平台：" + "、".join(p["label"] for p in model["login_gate"])
              + "（登录类在 Edge 登录；Token 类配置环境变量后新开终端/重启 WorkBuddy 再重跑）")
    if model.get("throttled"):
        print("\n被风控/入口失效（等一会儿或换网络再试，不用登录）："
              + "、".join("%s（%s）" % (p["label"], p["detail"][:40]) for p in model["throttled"]))
    if model.get("pending"):
        print("\n待扩展采集（脚本拿不到，需真实 Edge 扩展采集）："
              + "、".join("%s（%s）" % (p["label"], p["detail"][:60]) for p in model["pending"]))
    print("\n" + capture.POLICY_NOTE)
    print("价格口径：%s" % taxes.describe(cfg_global))
    print(bpolicy.describe(cfg_global))
    if model["warnings"]:
        print("\n注意：")
        for w in model["warnings"]:
            print("- %s" % w)


# ---------- 入口 ----------
def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description="出行票务查询：多平台票价 + 四块输出 + 历史/采样双记录")
    ap.add_argument("--from", dest="frm", help="出发地（默认取配置，广州）")
    ap.add_argument("--to", help="目的地（必填）")
    ap.add_argument("--date", help="出发日：2026-12-20 / 明天 / 周五 / 12-20")
    ap.add_argument("--window", type=int, help="前后 N 天（默认 3）")
    ap.add_argument("--calendar-days", type=int, help="2a 未来低价日历天数（默认 30，0=关）")
    ap.add_argument("--adults", type=int, help="人数（默认 1）")
    ap.add_argument("--cabin", help="舱位（本 skill 只支持 economy；公务/头等一律不采）")
    ap.add_argument("--only", help="只跑这些平台，逗号分隔：fliggy,rail12306")
    ap.add_argument("--no-history", action="store_true", help="不写业务历史")
    ap.add_argument("--no-report", action="store_true", help="不出 HTML")
    ap.add_argument("--json", action="store_true", help="输出 model JSON（给下游程序用）")
    ap.add_argument("--debug", action="store_true", help="打印采样记录路径与原始告警")
    a = ap.parse_args(argv)

    cfg = config.load()
    q = parse_query(a, cfg)
    if str(q.cabin or "").lower() != "economy":
        print("本 skill 只采经济舱（--cabin 仅支持 economy）；公务/头等舱采样已按需求移除。")
        return 2
    print("回述确认：%s → %s，出发日 %s（%s），%d 成人 %s，前后 ±%d 天"
          % (q.from_city, q.to_city, q.dep_date,
             WEEK[date.fromisoformat(q.dep_date).weekday()], q.adults,
             CABIN_LABEL.get(q.cabin, q.cabin), q.window))
    print("（默认出发地广州；机场不指定则查全城。改条件重跑即可。）\n")

    only = [x.strip() for x in (a.only or "").split(",") if x.strip()] or None
    t0 = datetime.now()
    results = registry.run(q, cfg, only=only,
                           echo=(lambda r: print("  · %s %s %d 条 %.1fs"
                                                 % (r.label, r.status, len(r.offers),
                                                    r.elapsed_ms / 1000), file=sys.stderr))
                           if not a.json else None)
    model = build_model(q, results, cfg)

    entry = history_entry(q, model)
    if not a.no_history:
        p = history.append_entry(entry)
        model["history_path"] = str(p)
    else:
        model["history_path"] = ""

    report_path = ""
    if not a.no_report:
        report_path = report_html.write(model, cfg)
        model["report_path"] = report_path

    if a.json:
        print(json.dumps(_jsonable(model), ensure_ascii=False, indent=2))
    else:
        print_blocks(model, cfg)
        if report_path:
            print("\nHTML 报告：%s" % report_path)
        if model.get("history_path"):
            print("业务历史：%s" % model["history_path"])
        print("采样记录：%d 份，见 %s" % (len(model["samples"]),
                                       os.path.dirname(model["samples"][0]) if model["samples"] else "—"))
        print("总耗时 %.1fs" % (datetime.now() - t0).total_seconds())

    try:
        removed = sampler.sweep()
        if removed and a.debug:
            print("已清理过期采样目录：%s" % ", ".join(removed))
    except Exception:
        pass
    return 0


def _jsonable(obj):
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items() if not k.startswith("_")}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(x) for x in obj]
    if hasattr(obj, "to_dict"):
        return _jsonable(obj.to_dict())
    return obj


if __name__ == "__main__":
    sys.exit(main())
