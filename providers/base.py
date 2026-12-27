#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""契约层 —— SPEC v1.3 §3.1。

本文件只约束「输入输出」，不含任何具体平台的字段名、URL、选择器。

四条解耦硬规则（§3.2）在本文件里的落点：
1. 一平台一文件  → 平台知识只出现在 providers/<platform>.py
2. 主流程零平台知识 → 主流程只认 ProviderResult / Offer
3. 异常不外溢    → Provider.safe_fetch() 兜底 catch，任何异常都转成 status
4. 可单独运行    → run_standalone()，`python -m providers.<name> --from .. --to .. --date ..`

新增平台 = 新建 providers/<name>.py + 在 registry.py 里注册一行（§3.4）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date as _date
from datetime import datetime, timedelta

# ---------- status 词表（写进采样记录，别改字面量） ----------
OK = "ok"
EMPTY = "empty"
LOGIN_REQUIRED = "login_required"
BLOCKED = "blocked"
NEEDS_CAPTURE = "needs_capture"      # 只能真浏览器采，当前无有效采集（不是被风控）
PARSE_ERROR = "parse_error"
TIMEOUT = "timeout"
ERROR = "error"
DISABLED = "disabled"

STATUS_LABEL = {
    OK: "成功",
    EMPTY: "无结果",
    LOGIN_REQUIRED: "需登录",
    BLOCKED: "被风控/遮挡",
    NEEDS_CAPTURE: "待扩展采集",
    PARSE_ERROR: "解析失败",
    TIMEOUT: "超时",
    ERROR: "出错",
    DISABLED: "未启用",
}


# ---------- 统一入参 ----------
@dataclass
class Query:
    from_city: str
    to_city: str
    dep_date: str                    # YYYY-MM-DD
    adults: int = 1
    cabin: str = "economy"           # 经济舱
    window: int = 3                  # ±N 天（第三块）
    lead_days: int = 7               # 历史窗口（2b）
    calendar_days: int = 30          # 2a 未来低价日历天数，0 = 不查

    def to_dict(self) -> dict:
        return {
            "from": self.from_city, "to": self.to_city, "date": self.dep_date,
            "adults": self.adults, "cabin": self.cabin,
            "window": self.window, "lead_days": self.lead_days,
            "calendar_days": self.calendar_days,
        }

    def dates(self, window: int | None = None) -> list[str]:
        """目标日 ±N 天，含目标日，升序。"""
        n = self.window if window is None else window
        d0 = _date.fromisoformat(self.dep_date)
        return [(d0 + timedelta(days=i)).isoformat() for i in range(-n, n + 1)]

    def calendar_dates(self) -> list[str]:
        if self.calendar_days <= 0:
            return []
        d0 = _date.fromisoformat(self.dep_date)
        return [(d0 + timedelta(days=i)).isoformat() for i in range(self.calendar_days)]


# ---------- 统一出参：一条报价 ----------
@dataclass
class Offer:
    """已归一化的单条报价。主流程与报告只读这里，不读原始响应。"""

    provider: str = ""
    kind: str = "flight"             # flight | rail | calendar
    date: str = ""                   # 该报价对应的出发日
    code: str = ""                   # 航班号 / 车次；calendar 为空
    carrier: str = ""                # 航司 / 铁路局
    dep_city: str = ""
    arr_city: str = ""
    dep_time: str = ""               # HH:MM
    arr_time: str = ""               # HH:MM（跨天加 +1）
    dep_point: str = ""              # 白云T3 / 广州南
    arr_point: str = ""              # 天府T2 / 成都东
    duration_min: int = 0            # 在途分钟
    price: float | None = None       # 到手价（见 price_note 口径）
    price_note: str = ""             # "含税" / "裸价" / "待确认"
    seat_class: str = ""             # 经济舱 / 二等座
    seats_left: str = ""             # "有" / "10" / "无" / ""
    transfer_city: str = ""          # 中转城市，空=直达
    segments: list = field(default_factory=list)   # 中转明细 [{code,dep,arr,dep_point,arr_point}]
    baggage: str = ""                # 行李额说明（本 skill 暂不比较，见 2026-12-10 决定）
    refund: str = ""                 # 退改说明
    deep_link: str = ""              # 官方/深链入口
    raw_price: str = ""              # 原始价格串，便于排查口径
    extra: dict = field(default_factory=dict)      # 平台特有展示字段（如 OTA 加价、席别价表）
    warnings: list = field(default_factory=list)

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        return d

    def sort_key(self):
        return (self.price if self.price is not None else 1e9, self.duration_min)


# ---------- 统一出参：一个平台本次采样 ----------
@dataclass
class ProviderResult:
    provider: str = ""
    label: str = ""
    kind: str = ""
    status: str = ERROR
    status_detail: str = ""
    offers: list = field(default_factory=list)      # list[Offer]
    elapsed_ms: int = 0
    sample_path: str = ""
    error: str = ""
    warnings: list = field(default_factory=list)
    invocation: dict = field(default_factory=dict)  # {type, cmd/url, ua}

    def to_dict(self) -> dict:
        return {
            "provider": self.provider, "label": self.label, "kind": self.kind,
            "status": self.status, "status_detail": self.status_detail,
            "offers": [o.to_dict() if isinstance(o, Offer) else o for o in self.offers],
            "elapsed_ms": self.elapsed_ms, "sample_path": self.sample_path,
            "error": self.error, "warnings": list(self.warnings),
            "invocation": self.invocation,
        }

    def offers_of(self, kind: str) -> list:
        return [o for o in self.offers if getattr(o, "kind", "") == kind]


# ---------- 平台基类 ----------
class Provider(ABC):
    name: str = "base"
    label: str = "未命名"
    kind: str = "flight"             # flight | rail | calendar
    requires_login: bool = False
    enabled: bool = True

    # 每个平台自己实现：抓取 → 归一化 → 返回 ProviderResult
    @abstractmethod
    def fetch(self, q: Query) -> ProviderResult: ...

    # 采样记录落盘（子类可覆盖以补 raw_ref / screenshot_ref）
    def sample_extra(self) -> dict:
        return {}

    def safe_fetch(self, q: Query, config: dict | None = None) -> ProviderResult:
        """唯一的对外入口。规则 3：异常绝不外溢。"""
        from core import sampler

        t0 = time.time()
        try:
            res = self.fetch(q)
            if res is None:
                raise RuntimeError("fetch() 返回 None")
            if not isinstance(res, ProviderResult):
                raise TypeError("fetch() 必须返回 ProviderResult，实际 %r" % type(res))
        except TimeoutError as e:
            res = ProviderResult(provider=self.name, label=self.label, kind=self.kind,
                                 status=TIMEOUT, error="TimeoutError: %s" % e,
                                 status_detail="平台内部超时")
        except BaseException as e:  # noqa: BLE001 —— 契约要求全部吞掉
            res = ProviderResult(provider=self.name, label=self.label, kind=self.kind,
                                 status=ERROR, error="%s: %s" % (type(e).__name__, e),
                                 status_detail="未捕获异常（已隔离）")
            if os.environ.get("TICKET_DEBUG"):
                traceback.print_exc()

        res.provider, res.label, res.kind = self.name, self.label, self.kind
        # 只采经济舱：公务/头等/商务舱报价在源头就丢掉，采样文件里也不留痕
        if res.offers:
            from core import normalize as _nz
            kept = _nz.econ_only(res.offers)
            if len(kept) != len(res.offers):
                dropped = len(res.offers) - len(kept)
                res.warnings.append("已剔除 %d 条非经济舱报价（只比经济舱）" % dropped)
                res.offers = kept
        # 空结果归一：ok 但没报价 = empty（报告与降级逻辑都要能分辨「查不到」和「出错」）
        if res.status == OK and not res.offers:
            res.status, res.status_detail = EMPTY, res.status_detail or "查到 0 条"
        if res.elapsed_ms <= 0:
            res.elapsed_ms = int((time.time() - t0) * 1000)

        if not res.sample_path:
            try:
                res.sample_path = sampler.record(
                    provider=self.name, label=self.label, kind=self.kind, query=q,
                    result=res, invocation=res.invocation, extra=self.sample_extra(),
                )
            except Exception as e:  # 采样失败不许影响主结果
                res.warnings.append("采样记录写入失败：%s" % e)
        return res

    # 每条 Offer 打上 provider / kind，免得各平台各写一遍
    def stamp(self, offers: list) -> list:
        for o in offers:
            o.provider = self.name
            if not o.kind or o.kind == "flight":
                o.kind = self.kind if self.kind in ("rail", "calendar") else o.kind
        return offers


# ---------- 单独运行（规则 4） ----------
def run_standalone(provider: Provider, argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m providers.%s" % provider.name,
        description="单独运行 %s（%s），输出与采样记录都独立可看。" % (provider.label, provider.name),
    )
    ap.add_argument("--from", dest="frm", default="广州")
    ap.add_argument("--to", dest="to", required=True)
    ap.add_argument("--date", required=True, help="YYYY-MM-DD")
    ap.add_argument("--window", type=int, default=0, help="±N 天（默认 0，只查目标日）")
    ap.add_argument("--calendar-days", type=int, default=0)
    ap.add_argument("--adults", type=int, default=1)
    ap.add_argument("--cabin", default="economy")
    ap.add_argument("--debug", action="store_true", help="打印采样记录全文")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    a = ap.parse_args(argv)

    q = Query(from_city=a.frm, to_city=a.to, dep_date=a.date, adults=a.adults,
              cabin=a.cabin, window=a.window, calendar_days=a.calendar_days)
    t0 = time.time()
    res = provider.safe_fetch(q)
    if a.json:
        print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
    else:
        print("[%s] %s %s  status=%s  %d 条  %dms"
              % (res.provider, res.label, q.dep_date, res.status, len(res.offers), res.elapsed_ms))
        if res.status_detail:
            print("  detail: %s" % res.status_detail)
        if res.error:
            print("  error : %s" % res.error)
        for w in res.warnings:
            print("  warn  : %s" % w)
        print("  sample: %s" % res.sample_path)
        for o in sorted(res.offers, key=lambda x: (x.date, x.sort_key()))[:40]:
            price = "—" if o.price is None else "¥%.0f" % o.price
            print("   %s %-8s %s→%s %-14s %-12s %-8s %s"
                  % (o.date, o.code or "-", o.dep_time or "-", o.arr_time or "-",
                     o.dep_point, o.arr_point, o.seat_class, price))
    if a.debug and res.sample_path:
        print("\n---- sample ----")
        try:
            with open(res.sample_path, "r", encoding="utf-8") as f:
                print(f.read())
        except Exception as e:
            print("读采样记录失败：%s" % e)
    print("\n耗时 %.1fs" % (time.time() - t0), file=sys.stderr)
    return 0 if res.status in (OK, EMPTY) else 1
