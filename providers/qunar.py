#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""去哪儿 —— providers/qunar.py（扩展采集，只做目标日单点）。

PC 老入口已死；触屏 H5 活着但接口有 Bella 签名墙（无签名回 1999 风控码），
脚本直连成本高 → 扩展采集落盘 → cli.py 读盘比价，与携程同构。
价格口径：裸价（2026-12-11 已对账），prices_are=bare。
操作步骤见 references/qunar.md；历史调研见 references/archive.md。
"""

from __future__ import annotations

import os
import sys
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import capture, config, normalize as nz, taxes          # noqa: E402
from providers.base import (                                       # noqa: E402
    EMPTY, NEEDS_CAPTURE, OK, PARSE_ERROR, Offer, ProviderResult, Query, run_standalone,
)
from providers.browser_provider import BrowserProbeProvider        # noqa: E402

MODE_EXTENSION = "extension"
MODE_BROWSER = "browser"

# 触屏列表入口（mode=browser 留证用；也是采集时要打开的那个页面）
ENTRY_TPL = ("https://touch.qunar.com/ncs/page/flightlist"
             "?depCity=%s&arrCity=%s&goDate=%s"
             "&from=touch_index_search&child=0&baby=0&cabinType=0")

BASIS_NOTE = ("去哪儿触屏列表「起」价；口径已对账（详情页明写不含机建燃油），"
              "按裸价补机建燃油")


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


class QunarProvider(BrowserProbeProvider):
    """默认读扩展采集；`mode=browser` 时才真开浏览器（必然 1999，留证用）。"""

    name = "qunar"
    label = "去哪儿"
    kind = "flight"
    requires_login = False          # 触屏列表需 Edge 登录态（不是免登录）；挡路的是 Bella 签名与频率墙
    enabled = True

    def _mode(self) -> str:
        m = str(config.provider_conf(self.name).get("mode") or MODE_EXTENSION).lower()
        return m if m in (MODE_EXTENSION, MODE_BROWSER) else MODE_EXTENSION

    def urls(self, q: Query) -> list[str]:
        return [ENTRY_TPL % (quote(q.from_city), quote(q.to_city), q.dep_date)]

    # 触屏页要移动 UA / viewport：已在 config.json > browser.providers.qunar.mobile = true 打开，
    # 由 core/browser.py 注入 MOBILE_UA + is_mobile + has_touch，无需在这里覆写。

    # ---------- 主入口 ----------
    def fetch(self, q: Query) -> ProviderResult:
        if self._mode() == MODE_BROWSER:
            return super().fetch(q)          # 保留 1999 / 入口失效的留证路径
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
                status_detail="去哪儿默认自动采集（目标日单点）；本次无有效采集（Bella 签名墙挡脚本），当前%s"
                              % (got["reason"] or "无采集"),
                warnings=["去哪儿应默认自动采集：用 Edge 扩展打开触屏 H5 列表页 → 读行（带 seats_left）→ "
                          "capture_write.py --provider qunar 落盘；本次未采到，其余平台照常"],
                invocation=inv)
        if got["stale"]:
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind,
                status=NEEDS_CAPTURE,
                status_detail=got["reason"] + "，不拿旧价当现价",
                warnings=["去哪儿采集过期（%s）；重采一次即可，过期数据不参与比价"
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
        if gross:
            warns.append("采集口径标为含税：若详情页出现「不含机建燃油」，应改回 bare")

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
                       "price_basis": BASIS_NOTE},
            ))
        if dropped:
            warns.append("剔除 %d 条无票报价（列表「起」价可能对应已售罄的销售政策，不当最低价用）"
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
    sys.exit(run_standalone(QunarProvider()))
