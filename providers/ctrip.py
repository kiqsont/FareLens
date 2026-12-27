#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""携程 —— providers/ctrip.py（扩展采集模式）。

脚本层（无头 Edge）吃 HTTP 432 whaleguard；真 Edge（扩展驱动）复用已登录的 Edge 会话才读得到列表（不是免登录）。
价格口径：列表价=裸价（¥340 + 机建50 + 燃油150 = ¥540，已对账）。
mode=extension（默认）只读 capture，无/过期 → needs_capture；mode=browser 仅留证。
详见 references/platforms.md。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import capture, config, normalize as nz, taxes          # noqa: E402
from providers.base import (                                       # noqa: E402
    NEEDS_CAPTURE, OK, PARSE_ERROR, EMPTY, Offer, ProviderResult, Query, run_standalone,
)
from providers.browser_provider import BrowserProbeProvider        # noqa: E402

MODE_EXTENSION = "extension"
MODE_BROWSER = "browser"


def _duration(dep: str, arr: str) -> int:
    """时刻差（分钟）；跨天按 +24h，返回正数。"""
    try:
        d = int(dep[:2]) * 60 + int(dep[3:5])
        a = int(arr[:2]) * 60 + int(arr[3:5])
    except Exception:
        return 0
    if a < d:
        a += 24 * 60
    return a - d


class CtripProvider(BrowserProbeProvider):
    """默认读扩展采集；`mode=browser` 时才真开浏览器（必然 432，留证用）。"""

    name = "ctrip"
    label = "携程"
    kind = "flight"
    requires_login = False          # 用的是用户已登录的 Edge，不再向我们要密码
    enabled = True

    def _mode(self) -> str:
        m = str(config.provider_conf(self.name).get("mode") or MODE_EXTENSION).lower()
        return m if m in (MODE_EXTENSION, MODE_BROWSER) else MODE_EXTENSION

    # ---------- 主入口 ----------
    def fetch(self, q: Query) -> ProviderResult:
        if self._mode() == MODE_BROWSER:
            return super().fetch(q)          # 保留 432 留证路径
        return self._fetch_from_capture(q)

    def _fetch_from_capture(self, q: Query) -> ProviderResult:
        c = config.provider_conf(self.name)
        got = capture.load(self.name, q.from_city, q.to_city, q.dep_date,
                           c.get("capture_ttl_min"))
        data = got["data"]
        inv = {"type": "extension", "capture": str(got["path"] or ""),
               "page_url": ((data or {}).get("page_url") or "")}

        if not got["found"] or not data:
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind,
                status=NEEDS_CAPTURE,
                status_detail="携程默认自动采集；本次无有效采集（脚本层 432，需真 Edge 扩展），当前%s"
                              % (got["reason"] or "无采集"),
                warnings=["携程应默认自动采集：用 Edge 扩展打开列表页 → 读行 → "
                          "capture_write.py --provider ctrip 落盘；本次未采到，其余平台照常"],
                invocation=inv)
        if got["stale"]:
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind,
                status=NEEDS_CAPTURE,
                status_detail=got["reason"] + "，不拿旧价当现价",
                warnings=["携程采集过期（%s）；重采一次即可，过期数据不参与比价"
                          % got["reason"]],
                invocation=inv)

        try:
            warns = capture.validate(data)
        except ValueError as e:
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind,
                status=PARSE_ERROR,
                status_detail="采集文件不合法：%s" % str(e)[:120],
                warnings=["修 capture 文件或重采：%s" % str(e)[:120]], invocation=inv)

        tax = taxes.estimate(q.from_city, q.to_city, 1)
        gross = str(data.get("prices_are")) == "gross"
        offers = []
        dropped = 0
        for r in data["rows"]:
            bare = nz.money(r.get("price"))
            if bare is None:
                continue
            if nz.seats_available(r.get("seats_left")) is False:
                dropped += 1
                continue
            # 中转行必须逐段算税：采集只给一个总价，不带航段明细
            tc = str(r.get("transfer_city") or "")
            row_tax = tax if not tc else taxes.estimate_transfer(q.from_city, q.to_city, tc)
            price = bare if gross else round(bare + row_tax["total"], 2)
            offers.append(Offer(
                provider=self.name, kind="flight", date=q.dep_date,
                code=str(r.get("code") or "").upper(),
                carrier=nz.carrier_norm(r.get("carrier") or ""),
                dep_city=q.from_city, arr_city=q.to_city,
                dep_time=str(r.get("dep") or ""), arr_time=str(r.get("arr") or ""),
                dep_point=nz.short_point(r.get("dep_point") or "", ""),
                arr_point=nz.short_point(r.get("arr_point") or "", ""),
                duration_min=_duration(str(r.get("dep") or ""), str(r.get("arr") or "")),
                price=price,
                price_note="平台已含税" if gross else "含机建+燃油(估)",
                seat_class=r.get("seat_class") or "经济舱",
                seats_left=nz.seats_text(r.get("seats_left")),
                transfer_city=str(r.get("transfer_city") or ""),
                refund=r.get("refund") or "",
                deep_link=inv["page_url"],
                raw_price=str(r.get("price")),
                extra={"bare_price": bare, "tax": 0 if gross else row_tax["total"],
                       "tax_detail": row_tax, "discount": r.get("discount") or "",
                       "aircraft": r.get("aircraft") or "",
                       "capture_ref": inv["capture"],
                       "captured_at": data.get("captured_at") or "",
                       "coverage": data.get("coverage") or {},
                       "price_basis": "携程列表「起」价（裸价，结算页已验机建+燃油）"},
            ))
        if dropped:
            warns.append("剔除 %d 条无票报价（列表「起」价可能对应已售罄政策，不当最低价用）"
                         % dropped)
        if not offers:
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind, status=EMPTY,
                status_detail=("采集里 %d 条全部无票/不可解析" % dropped) if dropped
                else "采集文件里没有可用报价", invocation=inv)

        self._env = {"engine": ((data.get("browser") or {}).get("engine") or "Edge"),
                     "backend": "extension", "headless": False,
                     "captured_at": data.get("captured_at") or "",
                     "age_min": got["age_min"], "rows": len(offers)}
        self._refs = {"raw_ref": inv["capture"], "screenshot_ref": ""}
        return ProviderResult(
            provider=self.name, label=self.label, kind=self.kind, status=OK,
            offers=nz.dedupe(self.stamp(offers)), warnings=warns, invocation=inv)


if __name__ == "__main__":
    sys.exit(run_standalone(CtripProvider()))
