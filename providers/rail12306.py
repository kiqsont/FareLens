#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""12306 直连（P1）—— 火车票余票 + 票价的**唯一权威源**。

平台知识全在本文件：端点、字段下标、席别码、票价「角」单位坑、预售期。

实测（2026-12-10）：
- `GET /otn/leftTicket/init` 预热 Cookie 后，`/otn/leftTicket/queryZ?...` 返余票
  （queryZ/G/A 后缀会变 → 先同源探 c_url，再打真实端点）
- `GET /otn/leftTicket/queryTicketPrice?...` 返票价：`{"O":"¥619.0","M":"¥991.0","9":"18700"}`
  → 带 ¥ 的是元；不带 ¥ 的席别（商务座 "18700"）是**角**，要除以 10
- 城市主站码（广州=GZQ）会聚合全市车站（广州南/广州东/广州白云）
- 预售期 15 天，超期须明说「未开售」，不静默返回空
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import ssl
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date as _date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import config, normalize as nz                     # noqa: E402
from providers.base import (                                  # noqa: E402
    EMPTY, ERROR, LOGIN_REQUIRED, OK, Offer, Provider, ProviderResult, Query, run_standalone,
)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
BASE = "https://kyfw.12306.cn"
INIT_URL = BASE + "/otn/leftTicket/init"
STATION_URL = BASE + "/otn/resources/js/framework/station_name.js"

# 余票字段下标 → 席别名（对真实返回逐位核对过，别凭记忆改）
SEAT_NUM_IDX = {32: "商务座", 31: "一等座", 30: "二等座", 33: "优选一等座",
                25: "特等座", 21: "高级软卧", 23: "软卧", 28: "硬卧",
                24: "软座", 29: "硬座", 26: "无座"}
# 票价接口席别码 → 席别名
SEAT_CODE = {"9": "商务座", "P": "特等座", "M": "一等座", "O": "二等座",
             "A9": "优选一等座", "A6": "高级软卧", "A4": "软卧", "A3": "硬卧",
             "A1": "硬座", "A2": "硬座", "WZ": "无座"}
IGNORE_PRICE_KEYS = {"MIN", "OT", "OTHER", "train_no", ""}
PRIMARY_ORDER = ["二等座", "硬卧", "硬座", "一等座", "软卧", "商务座", "无座"]
PRE_SALE_DAYS = 15


def _opener():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
        urllib.request.HTTPSHandler(context=ctx))


def _get(op, url: str, referer: str = INIT_URL, tries: int = 3, timeout: int = 25) -> str:
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA, "Referer": referer,
                "Accept": "*/*", "Accept-Language": "zh-CN,zh;q=0.9"})
            return op.open(req, timeout=timeout).read().decode("utf-8", "ignore")
        except Exception as e:                                  # 限流/抖动重试
            last = e
            time.sleep(1.2 * (i + 1))
    raise RuntimeError("12306 请求失败：%s" % last)


class Rail12306Provider(Provider):
    name = "rail12306"
    label = "12306"
    kind = "rail"
    requires_login = False
    enabled = True

    def __init__(self):
        self._op = None
        self._names = None       # name → telecode
        self._codes = None       # telecode → name
        self._cache_hit = False

    # ---- 会话与站点表 ----
    def op(self):
        if self._op is None:
            self._op = _opener()
            _get(self._op, INIT_URL)
        return self._op

    def stations(self) -> tuple[dict, dict]:
        if self._names:
            return self._names, self._codes
        cfg = config.load()
        days = int(cfg.get("rail12306", {}).get("station_cache_days", 7))
        cache_dir = config.dir_path("samples_dir") / ".cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache = cache_dir / "stations.js"
        js = None
        if cache.exists() and time.time() - cache.stat().st_mtime < days * 86400:
            js = cache.read_text(encoding="utf-8", errors="ignore")
            self._cache_hit = True
        if not js or "@" not in js:
            js = _get(self.op(), STATION_URL)
            try:
                cache.write_text(js, encoding="utf-8")
            except Exception:
                pass
            self._cache_hit = False
        names, codes = {}, {}
        for seg in js.split("@"):
            parts = seg.split("|")
            if len(parts) < 3 or not parts[1] or not parts[2]:
                continue
            names[parts[1]] = parts[2]
            codes[parts[2]] = parts[1]
        if not names:
            raise RuntimeError("站点表解析失败（%d 字节）" % len(js))
        self._names, self._codes = names, codes
        return names, codes

    def resolve(self, city: str) -> tuple[str, str]:
        """城市/站名 → (显示名, telecode)。城市主站码会聚合全市车站。"""
        names, codes = self.stations()
        q = (city or "").strip()
        if q.upper() in codes:
            return codes[q.upper()], q.upper()
        if q in names:
            return q, names[q]
        cands = sorted([n for n in names if q and (q in n or n in q)], key=lambda n: (len(n), n))
        if not cands:
            raise RuntimeError("12306 车站表里找不到「%s」" % city)
        return cands[0], names[cands[0]]

    # ---- 余票 ----
    def left_tickets(self, fcode: str, tcode: str, day: str) -> list[str]:
        qs = urllib.parse.urlencode({
            "leftTicketDTO.train_date": day,
            "leftTicketDTO.from_station": fcode,
            "leftTicketDTO.to_station": tcode,
            "purpose_codes": "ADULT"})
        raw = _get(self.op(), "%s/otn/leftTicket/queryZ?%s" % (BASE, qs))
        try:
            data = json.loads(raw)
        except Exception:
            raise RuntimeError("12306 返回非 JSON（疑似风控），稍后再试")
        if not isinstance(data, dict):
            raise RuntimeError("12306 返回结构异常")
        if data.get("c_url"):                                  # 端点后缀轮换
            raw = _get(self.op(), "%s/otn/%s?%s" % (BASE, data["c_url"], qs))
            data = json.loads(raw)
        if data.get("status") is False and not data.get("data"):
            msgs = data.get("messages") or []
            if any("登录" in str(m) for m in msgs):
                raise PermissionError("12306 要求登录：%s" % msgs)
            return []
        return ((data.get("data") or {}).get("result") or [])

    def parse_row(self, raw: str) -> dict | None:
        f = raw.split("|")
        if len(f) < 34:
            return None
        def g(i):
            return f[i] if i < len(f) else ""
        _, codes = self.stations()
        seats = {}
        for idx, label in SEAT_NUM_IDX.items():
            seats[label] = nz.seats_text(g(idx))
        return {
            "train_no": g(2), "code": g(3),
            "from_code": g(6), "to_code": g(7),
            "from_name": codes.get(g(6), g(6)), "to_name": codes.get(g(7), g(7)),
            "from_no": g(16), "to_no": g(17),
            "dep": nz.hm(g(8)), "arr": nz.hm(g(9)),
            "duration": nz.duration_min(g(10)),
            "bookable": g(11) == "Y",
            "seat_types": g(35),
            "seats": seats,
            "secret": g(0),
        }

    # ---- 票价（12306 独有的权威字段） ----
    def price_of(self, train: dict, day: str) -> dict:
        qs = urllib.parse.urlencode({
            "train_no": train["train_no"], "from_station_no": train["from_no"],
            "to_station_no": train["to_no"], "seat_types": train["seat_types"] or "OM9",
            "train_date": day})
        raw = _get(self.op(), "%s/otn/leftTicket/queryTicketPrice?%s" % (BASE, qs),
                   timeout=20)
        data = json.loads(raw)
        if not data.get("status"):
            return {}
        out = {}
        for k, v in (data.get("data") or {}).items():
            if k in IGNORE_PRICE_KEYS or not isinstance(v, (str, int, float)):
                continue
            label = SEAT_CODE.get(k)
            if not label:
                continue
            val = nz.money(v)
            if val:
                out.setdefault(label, val)     # 同席别码可能重复，取首个
        return out

    def _pick_primary(self, seats: dict, prices: dict) -> tuple[str, float | None]:
        for label in PRIMARY_ORDER:
            if prices.get(label):
                return label, prices[label]
        if prices:
            return sorted(prices.items(), key=lambda kv: kv[1])[0]
        return "", None

    def _offer(self, train: dict, day: str, prices: dict | None) -> Offer:
        prices = prices or {}
        seat, price = self._pick_primary(train["seats"], prices)
        extra = {
            "seat_prices": {k: v for k, v in sorted(prices.items(), key=lambda kv: kv[1])},
            "seat_left_map": train["seats"],
            "bookable": train["bookable"],
            "from_station": train["from_name"], "to_station": train["to_name"],
            "price_source": "12306 官方（queryTicketPrice）" if prices else "未取到",
            "fields_missing": [] if prices else ["price_12306"],
        }
        o = Offer(
            provider=self.name, kind="rail", date=day, code=train["code"], carrier="国铁",
            dep_city="", arr_city="",
            dep_time=train["dep"], arr_time=train["arr"],
            dep_point=nz.short_point(train["from_name"]),
            arr_point=nz.short_point(train["to_name"]),
            duration_min=train["duration"], price=price,
            price_note="12306 官方价" if price else "未取到",
            seat_class=seat, seats_left=train["seats"].get(seat, "") if seat else "",
            extra=extra,
        )
        if nz.next_day_flag(o.dep_time, o.arr_time):
            o.arr_time += "+1"
        return o

    # ---- 主入口 ----
    def fetch(self, q: Query) -> ProviderResult:
        cfg = config.load()
        rcfg = config.provider_conf("rail12306", cfg)
        limit = int(rcfg.get("price_lookup_limit", 10))
        workers = max(1, int(rcfg.get("price_workers", 4)))

        fname, fcode = self.resolve(q.from_city)
        tname, tcode = self.resolve(q.to_city)
        warnings: list[str] = []
        offers: list[Offer] = []

        # 预售期检查（§10：超预售期明说未开售，不静默空）
        today = _date.today()
        dep = _date.fromisoformat(q.dep_date)
        if (dep - today).days > PRE_SALE_DAYS:
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind, status=EMPTY,
                status_detail="12306 预售期 %d 天，%s 尚未开售（今天 %s）"
                              % (PRE_SALE_DAYS, q.dep_date, today.isoformat()),
                warnings=["超出预售期，火车票无法查价；开售后再查"],
                invocation={"type": "http", "url": BASE + "/otn/leftTicket/queryZ"},
            )

        try:
            raws = self.left_tickets(fcode, tcode, q.dep_date)
        except PermissionError as e:
            return ProviderResult(provider=self.name, label=self.label, kind=self.kind,
                                  status=LOGIN_REQUIRED, status_detail=str(e),
                                  invocation={"type": "http", "url": BASE})
        except Exception as e:
            return ProviderResult(provider=self.name, label=self.label, kind=self.kind,
                                  status=ERROR, error=str(e),
                                  status_detail="余票查询失败",
                                  invocation={"type": "http", "url": BASE})

        trains = [t for t in (self.parse_row(r) for r in raws) if t]
        # 剔除占位行（车次时刻全 0：停运/占位记录，别当 00:00 卖票）
        day_trains = [t for t in trains if t["dep"] not in ("", "00:00") and t["duration"] > 0]
        if len(day_trains) < len(trains):
            warnings.append("剔除 %d 条时刻占位行（00:00 / 历时 0）" % (len(trains) - len(day_trains)))
        # 只对有票的车次取价（省钱省时），按 高铁优先 + 发车时间 排序
        ranked = sorted(day_trains, key=lambda t: (
            0 if t["code"].startswith(("G", "D", "C")) else 1,
            0 if any(v not in ("—", "无") for v in t["seats"].values()) else 1,
            t["dep"]))
        priced_codes = ranked[:limit]

        prices: dict[str, dict] = {}
        if priced_codes:
            with ThreadPoolExecutor(max_workers=workers) as ex:
                futs = {ex.submit(self.price_of, t, q.dep_date): t for t in priced_codes}
                for fut, t in futs.items():
                    try:
                        prices[t["train_no"]] = fut.result()
                    except Exception as e:
                        prices[t["train_no"]] = {}
                        warnings.append("%s 票价取不到：%s" % (t["code"], e))
        unpriced = len(day_trains) - len(priced_codes)
        if unpriced > 0:
            warnings.append("为控速只对 %d 趟取票价，另 %d 趟仅有余票（可加 --only rail12306 单跑或调 price_lookup_limit）"
                            % (len(priced_codes), unpriced))

        for t in day_trains:
            offers.append(self._offer(t, q.dep_date, prices.get(t["train_no"])))

        # 第三块：±N 天 只给「有没有票 / 最低价」的聚合行
        if q.window > 0:
            codes_for_price = [t["code"] for t in priced_codes[:3]]
            for day in [d for d in q.dates() if d != q.dep_date]:
                if (_date.fromisoformat(day) - today).days > PRE_SALE_DAYS:
                    offers.append(Offer(provider=self.name, kind="rail", date=day,
                                        code="", price=None, seat_class="",
                                        dep_point="", arr_point="",
                                        extra={"aggregate": True, "not_on_sale": True,
                                               "note": "未开售"}))
                    continue
                try:
                    rows = [t for t in (self.parse_row(r) for r in self.left_tickets(fcode, tcode, day)) if t]
                except Exception as e:
                    warnings.append("%s 余票查不到：%s" % (day, e))
                    continue
                has_ticket = any(v not in ("—", "无", "未开售") for t in rows for v in t["seats"].values())
                mins = []
                for t in rows:
                    if t["code"] in codes_for_price and any(
                            v not in ("—", "无") for v in t["seats"].values()):
                        try:
                            p = self.price_of(t, day)
                        except Exception:
                            continue
                        m = self._pick_primary(t["seats"], p)[1]
                        if m:
                            mins.append(m)
                offers.append(Offer(
                    provider=self.name, kind="rail", date=day, code="", carrier="国铁",
                    price=min(mins) if mins else None, price_note="12306 官方价" if mins else "采样未取价",
                    seat_class="最低席别" if mins else "",
                    seats_left="有" if has_ticket else ("无" if rows else "—"),
                    extra={"aggregate": True, "trains": len(rows),
                           "priced_trains": len(mins),
                           "note": "" if mins else "仅查余票未逐趟取价"},
                ))

        offers = nz.dedupe(self.stamp(offers))
        status = OK if offers else EMPTY
        detail = "" if offers else "%s→%s %s 没有查到车次" % (fname, tname, q.dep_date)
        return ProviderResult(
            provider=self.name, label=self.label, kind=self.kind, status=status,
            status_detail=detail, offers=offers, warnings=warnings,
            invocation={"type": "http", "url": BASE + "/otn/leftTicket/queryZ",
                        "route": "%s(%s) → %s(%s)" % (fname, fcode, tname, tcode),
                        "station_cache": "hit" if self._cache_hit else "miss"},
        )


if __name__ == "__main__":
    sys.exit(run_standalone(Rail12306Provider()))
