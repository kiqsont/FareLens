#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""机票到手价 = 裸票价 + 机建 + 燃油。

飞猪 ticketPrice 是券后裸票价（不含机建燃油），到手价必须在这里补税。
税费档位唯一来源：config.json > pricing.taxes（当前 2026-12-05 起：机建 50/段，
燃油每航段 ≤800km 80、>800km 150）；中转/经停逐段累加。
标准一变只改 config.json，并同步 references/pricing.md 的变动表。
"""

from __future__ import annotations

import math

from core import config
from core.normalize import distance_km


def _bands(cfg: dict) -> list[dict]:
    return list((cfg.get("pricing", {}).get("taxes") or {}).get("fuel_bands") or [])


def _band_fee(d: float | None, cfg: dict) -> tuple[float, str, list[str]]:
    """单航段燃油费（按该段距离取档）。"""
    bands = sorted(_bands(cfg), key=lambda x: float(x.get("max_km", 0)))
    warns = []
    if d is None:
        fee = max([float(b.get("fee", 0)) for b in bands] or [150])
        return fee, "未知航距（按最远档估）", ["城市坐标缺失，该段燃油按最远档估算"]
    prev = 0
    for b in bands:
        mx = int(float(b.get("max_km", 0)))
        if d <= mx:
            label = ("≤%dkm" % mx) if mx < 20000 else (">%dkm" % prev)
            return float(b.get("fee", 0)), label, warns
        prev = mx
    fee = max([float(b.get("fee", 0)) for b in bands] or [150])
    return fee, "超出配置档位", ["航距超出配置档位，燃油按最高档估算"]


def estimate_itinerary(pairs: list, cfg: dict | None = None) -> dict:
    """按**航段**算到手税费：每段 = 机建 + 该段距离对应燃油，累加。

    为什么必须逐段：中转两段各按各的距离取档。
    实测对账（广州→昆明）：直达 50+150 = 200；经一个 ≤800km 枢纽中转 = 200+(50+80) = 330，
    正好对上飞猪官网同时出现的 200 和 330。按「全程距离×段数」算会得到 400，明显偏高。
    """
    cfg = cfg or config.load()
    t = (cfg.get("pricing", {}).get("taxes") or {})
    airport = float(t.get("airport_fee", 50))
    pairs = [(a, b) for a, b in (pairs or [])] or []
    if not pairs:
        return {"airport_fee": 0.0, "fuel_fee": 0.0, "total": 0.0, "segments": 0,
                "distance_km": None, "band": "", "basis": "无航段信息",
                "effective": t.get("effective", ""), "per_segment": [], "warnings": []}

    warnings, per = [], []
    total_airport = total_fuel = 0.0
    for a, b in pairs:
        d = distance_km(a, b)
        fuel, band, w = _band_fee(d, cfg)
        warnings += w
        total_airport += airport
        total_fuel += fuel
        per.append({"from": a, "to": b, "distance_km": None if d is None else int(round(d)),
                    "band": band, "airport_fee": airport, "fuel_fee": fuel,
                    "subtotal": airport + fuel})
    total = round(total_airport + total_fuel, 2)
    seg_txt = "；".join("%s→%s %dkm %s %.0f+%.0f" % (
        p["from"], p["to"], p["distance_km"] or 0, p["band"], p["airport_fee"], p["fuel_fee"])
        for p in per)
    return {
        "airport_fee": round(total_airport, 2),
        "fuel_fee": round(total_fuel, 2),
        "total": total,
        "segments": len(per),
        "distance_km": sum(p["distance_km"] or 0 for p in per) or None,
        "band": "；".join(p["band"] for p in per),
        "basis": "%s（%s 标准）" % (seg_txt, t.get("effective", "未标注")),
        "effective": t.get("effective", ""),
        "per_segment": per,
        "warnings": sorted(set(warnings)),
    }


def estimate(from_city: str, to_city: str, segments: int = 1,
             cfg: dict | None = None) -> dict:
    """单航段/同航段重复的简化入口（日历价没段明细时用）。"""
    n = max(1, int(segments or 1))
    return estimate_itinerary([(from_city, to_city)] * n, cfg)


def estimate_transfer(from_city: str, to_city: str, transfer_city: str = "",
                      cfg: dict | None = None) -> dict:
    """采集行专用：给了中转城市就逐段算，没给就按直达一段算。

    为什么必须有这一层：携程/去哪儿列表里的**中转票也是裸价**（详情页明写
    「以下价格不含机建燃油」），但它们只回一个总价、不带航段明细。
    以前一律按 `estimate(...,1)` 加税 → 广州→香格里拉 中转票只加 200，
    少算 130（正解是 广州→成都 200 + 成都→迪庆 130 = 330）。
    """
    tc = (transfer_city or "").strip()
    if tc and tc != (to_city or "").strip():
        return estimate_itinerary([(from_city, tc), (tc, to_city)], cfg)
    return estimate(from_city, to_city, 1, cfg)


def describe(cfg: dict | None = None) -> str:
    """一句话口径说明，报告脚注用。"""
    cfg = cfg or config.load()
    t = (cfg.get("pricing", {}).get("taxes") or {})
    parts, prev = [], 0
    for b in sorted(_bands(cfg), key=lambda x: float(x.get("max_km", 0))):
        mx, fee = int(float(b.get("max_km", 0))), int(float(b.get("fee", 0)))
        label = "≤%dkm" % mx if mx < 20000 else ">%dkm" % prev
        parts.append("%s %d 元" % (label, fee))
        prev = mx
    bands = " / ".join(parts)
    return ("到手价 = 裸票价 + 机建 %s 元/段 + 燃油（%s，%s 起执行，按航段距离分档）"
            % (int(float(t.get("airport_fee", 50))), bands or "—", t.get("effective", "未标注")))
