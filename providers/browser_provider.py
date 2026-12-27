#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""浏览器平台的公共骨架（P2）。

各平台文件只负责两件事：**入口 URL 列表** + **页面怎么解析**；
会话、判闸、留证、异常转 status、采样回填全在这里，避免四份复制粘贴。

子类约定：
    urls(q)       -> [url, ...]  按优先级试
    parse(s, q)   -> (offers, warnings)   s 是 BrowserSession
未实现解析时返回 ([], ["解析未实现"]) → 主流程记 parse_error 并把 raw 快照留在采样里。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import browser as br, config, normalize as nz        # noqa: E402
from providers.base import (                                   # noqa: E402
    BLOCKED, EMPTY, ERROR, LOGIN_REQUIRED, OK, PARSE_ERROR, Provider,
    ProviderResult, Query,
)


class BrowserProbeProvider(Provider):
    requires_login = True
    enabled = False
    settle_ms = 5000

    # ---- 子类实现 ----
    def urls(self, q: Query) -> list[str]:
        raise NotImplementedError

    def parse(self, s, q: Query) -> tuple[list, list[str]]:
        return [], ["解析规则未实现（先跑通采样路径，数据解析按需再接）"]

    # ---- 统一流程 ----
    def fetch(self, q: Query) -> ProviderResult:
        cfg = config.load()
        c = config.provider_conf(self.name)
        settle = int(c.get("settle_ms", self.settle_ms))
        headless = c.get("headless")
        tag = "%s-%s-%s" % (nz.city_iata(q.from_city), nz.city_iata(q.to_city), q.dep_date)
        tried, notes = [], []          # notes: (status, detail) 每个入口一条

        try:
            with br.BrowserSession(self.name, cfg, headless=headless) as s:
                s.route_tag = tag
                for url in self.urls(q):
                    code = s.goto(url)
                    s.wait(settle)
                    txt = s.text()
                    status, detail = s.classify(code, txt, requested_url=url)
                    tried.append({"url": url, "http": code, "final_url": s.url(),
                                  "status": status, "len": len(txt)})
                    notes.append((status, detail))
                    if status in (LOGIN_REQUIRED, BLOCKED):
                        continue                      # 试下一个入口（可能是不同产品线）
                    if status != OK:
                        continue
                    offers, warnings = self.parse(s, q)
                    self._refs = s.artifacts(tag)
                    self._env = s.env()
                    if not offers:
                        return ProviderResult(
                            provider=self.name, label=self.label, kind=self.kind,
                            status=PARSE_ERROR,
                            status_detail="；".join(warnings) or "页面可访问但解析不出报价",
                            warnings=["%s 采样已留 raw HTML + 截图，按 references/sampling.md 修解析"
                                      % self.label],
                            invocation={"type": "browser", "url": url,
                                        "final_url": s.url(), "tried": tried})
                    offers = nz.dedupe(self.stamp(offers))
                    return ProviderResult(
                        provider=self.name, label=self.label, kind=self.kind, status=OK,
                        offers=offers, warnings=warnings,
                        invocation={"type": "browser", "url": url,
                                    "final_url": s.url(), "tried": tried})
                # 所有入口都不可用：优先报「最有信息量」的那条（风控/登录 > 单纯 4xx）
                self._refs = s.artifacts(tag)
                self._env = s.env()
                login = any(st == LOGIN_REQUIRED for st, _ in notes)
                informative = [d for st, d in notes
                               if st in (LOGIN_REQUIRED, BLOCKED) and not d.startswith("HTTP 4")]
                last_detail = informative[0] if informative else (
                    notes[0][1] if notes else "没有可用入口")
                return ProviderResult(
                    provider=self.name, label=self.label, kind=self.kind,
                    status=LOGIN_REQUIRED if login else BLOCKED,
                    status_detail=last_detail,
                    warnings=["%s：%s（仅停本平台，其他照常）" % (self.label, last_detail)],
                    invocation={"type": "browser", "url": tried[-1]["url"] if tried else "",
                                "tried": tried})
        except Exception as e:
            is_policy = type(e).__name__ == "BrowserPolicyError"
            detail = "浏览器来源不符合策略" if is_policy else "浏览器会话失败"
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind, status=ERROR,
                status_detail=detail,
                error=" ".join(str(e).split())[:300],
                warnings=(["%s 未启动浏览器：%s" % (self.label, " ".join(str(e).split())[:160])]
                          if is_policy else []),
                invocation={"type": "browser", "url": ""})

    def sample_extra(self) -> dict:
        ex = dict(getattr(self, "_refs", {}) or {})
        ex["env"] = getattr(self, "_env", {}) or {"engine": None, "headless": None,
                                                  "logged_in": None}
        return ex
