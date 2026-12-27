#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""注册表 + 并发调度 + 异常隔离 + 连续失败降级（SPEC §3.3 / §3.4）。

主流程只调 `run()`，拿一堆 ProviderResult。这里**不许出现任何平台专属逻辑**——
新增平台就是在 PROVIDERS 里多一行（§3.4）。
"""

from __future__ import annotations

import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import config, sampler                              # noqa: E402
from providers.base import (                                  # noqa: E402
    BLOCKED, DISABLED, EMPTY, ERROR, LOGIN_REQUIRED, OK, PARSE_ERROR, TIMEOUT,
    ProviderResult, Query,
)

# ---- 平台注册（一行一个平台，§3.4） ----
PROVIDERS: dict = {}


def register(provider) -> None:
    PROVIDERS[provider.name] = provider


def _load_all() -> None:
    if PROVIDERS:
        return
    from providers.airline_site import AirlineSiteProvider
    from providers.ctrip import CtripProvider
    from providers.fliggy import FliggyProvider
    from providers.meituan import MeituanProvider
    from providers.qunar import QunarProvider
    from providers.rail12306 import Rail12306Provider
    from providers.tongcheng_calendar import TongchengProvider
    for cls in (FliggyProvider, Rail12306Provider, TongchengProvider,
                QunarProvider, CtripProvider, MeituanProvider,
                AirlineSiteProvider):
        register(cls())


def providers(cfg: dict | None = None) -> list:
    _load_all()
    cfg = cfg or config.load()
    out = []
    for name, p in PROVIDERS.items():
        conf = cfg.get("providers", {}).get(name, {})
        p.enabled = bool(conf.get("enabled", p.enabled))
        out.append(p)
    return out


FAIL_STATUSES = {ERROR, PARSE_ERROR, TIMEOUT, BLOCKED}
GOOD_STATUSES = {OK, EMPTY}


def _skip_because_flaky(name: str, state: dict, max_fail: int) -> str:
    rec = state.get(name) or {}
    if int(rec.get("count", 0)) >= max_fail:
        return "连续失败 %d 次，本次跳过（§3.3 降级），上次：%s" % (
            rec.get("count"), (rec.get("last_error") or "")[:120])
    return ""


def run(q: Query, cfg: dict | None = None, only: list[str] | None = None,
        echo=None) -> list[ProviderResult]:
    """并发跑每个平台；一个挂了不影响其他。"""
    cfg = cfg or config.load()
    max_fail = int(cfg.get("degrade", {}).get("max_consecutive_failures", 3))
    state = sampler.load_fail_state()

    picked = []
    for p in providers(cfg):
        if only and p.name not in only:
            continue
        picked.append(p)

    results: list[ProviderResult] = []
    jobs = {}
    skipped = []
    for p in picked:
        if not p.enabled:
            results.append(ProviderResult(
                provider=p.name, label=p.label, kind=p.kind, status=DISABLED,
                status_detail="config.json 里 enabled=false", invocation={"type": "-"}))
            continue
        why = _skip_because_flaky(p.name, state, max_fail)
        if why:
            results.append(ProviderResult(
                provider=p.name, label=p.label, kind=p.kind, status=DISABLED,
                status_detail=why, warnings=[why], invocation={"type": "-"}))
            skipped.append(p.name)
            continue
        jobs[p.name] = p

    if jobs:
        with ThreadPoolExecutor(max_workers=len(jobs)) as ex:
            fut = {ex.submit(p.safe_fetch, q, cfg): p for p in jobs.values()}
            for f in as_completed(fut, timeout=None):
                p = fut[f]
                limit = int(cfg.get("providers", {}).get(p.name, {}).get("timeout_s", 120))
                try:
                    # 已经跑完；超时保护靠各 provider 内部（urllib/subprocess timeout）
                    res = f.result(timeout=0)
                except Exception as e:                       # 理论上不会到（safe_fetch 全 catch）
                    res = ProviderResult(provider=p.name, label=p.label, kind=p.kind,
                                         status=TIMEOUT, error=str(e),
                                         status_detail="调度层兜底超时（%ds）" % limit)
                    try:
                        res.sample_path = sampler.record(
                            provider=p.name, label=p.label, kind=p.kind, query=q,
                            result=res, invocation={"type": "-", "timeout_s": limit})
                    except Exception:
                        pass
                results.append(res)
                if echo:
                    echo(res)

    # 连续失败计数
    names = {r.provider for r in results}
    for r in results:
        if r.provider in skipped:
            continue
        if r.status in FAIL_STATUSES:
            rec = state.setdefault(r.provider, {"count": 0})
            rec["count"] = int(rec.get("count", 0)) + 1
            rec["last_error"] = (r.error or r.status_detail)[:200]
            rec["date"] = time.strftime("%Y-%m-%d")
        elif r.status in GOOD_STATUSES:
            state.pop(r.provider, None)
    sampler.save_fail_state({k: v for k, v in state.items() if k in
                             {p.name for p in providers(cfg)} | names})

    order = {p.name: i for i, p in enumerate(providers(cfg))}
    results.sort(key=lambda r: order.get(r.provider, 99))
    return results


def sweep_samples(keep_days: int | None = None) -> list[str]:
    return sampler.sweep(keep_days)
