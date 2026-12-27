#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""综合排序（SPEC §4 第四块）。

门到门 = 在途 + 高铁 40min / 飞机 120min + 两端市内接驳。
市内接驳没有地图数据就不瞎编 → 由 config.score.city_transfer_min 显式给（默认 0），
报告里把「只算了机场/车站流程时间」写清楚。
"""

from __future__ import annotations

from core import config

KIND_LABEL = {"flight": "飞机", "rail": "高铁/火车"}


def overhead_min(kind: str, cfg: dict | None = None) -> int:
    cfg = cfg or config.load()
    s = cfg.get("score", {})
    base = int(s.get("airport_overhead_min", 120)) if kind == "flight" else int(s.get("station_overhead_min", 40))
    return base + int(s.get("city_transfer_min", 0))


def door_to_door(offer, cfg: dict | None = None) -> int:
    return int(offer.duration_min or 0) + overhead_min(offer.kind, cfg)


def score_of(offer, cfg: dict | None = None) -> float:
    """可解释的效用分：价格 + 门到门分钟 × 每分钟时间价值。越小越好。"""
    cfg = cfg or config.load()
    tval = float(cfg.get("score", {}).get("time_value_per_min", 1.0))
    price = offer.price if offer.price is not None else 1e9
    return price + door_to_door(offer, cfg) * tval


def ranked(offers: list, cfg: dict | None = None) -> list:
    return sorted([o for o in offers if o.price is not None], key=lambda o: score_of(o, cfg))


def pick(offers: list, cfg: dict | None = None) -> dict:
    """推荐 / 最省钱 / 最快 + 「为什么不是最便宜那班」。"""
    pool = [o for o in offers if o.price is not None and not o.extra.get("aggregate")]
    # evaluate_only 的源（仅作参考列的报价）只在「没有别的可用报价」时才兜底进结论
    pool = ([o for o in pool if not o.extra.get("evaluate_only")]
            or pool)
    if not pool:
        return {"recommended": None, "cheapest": None, "fastest": None, "reason": ""}
    by_score = ranked(pool, cfg)
    cheapest = min(pool, key=lambda o: (o.price, door_to_door(o, cfg)))
    fastest = min(pool, key=lambda o: (door_to_door(o, cfg), o.price))
    best = by_score[0]
    reason = ""
    if best is cheapest or (best.price or 0) <= (cheapest.price or 0):
        reason = "既是最便宜也在合理时间内"
    else:
        more = best.price - cheapest.price          # 推荐比最省贵多少
        save = door_to_door(cheapest, cfg) - door_to_door(best, cfg)   # 推荐省多少分钟
        label = cheapest.code or cheapest.seat_class
        if cheapest.seat_class and cheapest.seat_class not in label:
            label += "（%s" % cheapest.seat_class
            label += "，在途 %s）" % _hm(cheapest.duration_min) if cheapest.duration_min else "）"
        elif cheapest.duration_min and cheapest.kind == "flight":
            label += "（在途 %s）" % _hm(cheapest.duration_min)
        parts = ["比最便宜的%s贵 ¥%d" % (label, round(more))]
        if save > 0:
            parts.append("但门到门少 %d 分钟（%s）" % (save, _hm(save)))
        elif save < 0:
            parts.append("而且门到门还多 %d 分钟（%s）" % (-save, _hm(-save)))
        reason = "，".join(parts)
    return {"recommended": best, "cheapest": cheapest, "fastest": fastest, "reason": reason}


def reschedule_advice(target_offer, window_prices: dict, cfg: dict | None = None) -> str:
    """改期建议：±天里比目标日便宜多少。window_prices = {date: 最低价}。"""
    if not target_offer or target_offer.price is None or not window_prices:
        return ""
    tgt_date = target_offer.date
    tgt = target_offer.price
    cheaper = [(d, p) for d, p in window_prices.items() if p and d != tgt_date and p < tgt - 1]
    if not cheaper:
        return "目标日已是前后三天里的低位，没有更便宜的改期窗口"
    d, p = min(cheaper, key=lambda kv: kv[1])
    return "%s 走可省 ¥%d（%s 出发）" % (d[5:], round(tgt - p), d)


def _hm(minutes: int) -> str:
    m = int(minutes)
    return "%dh%02d" % (m // 60, m % 60) if m >= 60 else "%dmin" % m
