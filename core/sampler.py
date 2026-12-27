#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""采样记录（SPEC §9.2）——「怎么查的、查到什么、为什么没查到」。

跟业务历史（tools/.ticket_history/，给人看、可手改）完全两套，别混。

目录：
  tools/.ticket_samples/
  ├── 2026-12-10/
  │   ├── fliggy__CAN-CTU__2026-12-20__1213.json
  │   └── ...
  ├── 2026-12-10_summary.md      ← 当日汇总，长期保留
  └── raw/                       ← 原始响应/截图，>200KB 截断单独存
"""

from __future__ import annotations

import json
import os
import re
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

from core import config


def _city_code(name: str) -> str:
    try:
        from core.normalize import city_iata
        return city_iata(name)
    except Exception:
        return "UNK"


def samples_dir(create: bool = True) -> Path:
    return config.dir_path("samples_dir", create=create)


def _raw_dir(day: str) -> Path:
    d = samples_dir() / "raw"
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_raw(name: str, content: str | bytes, day: str) -> str:
    """原始响应落盘：超 raw_max_kb 截断并标注（§9.2 保留策略）。"""
    cfg = config.load()
    limit = int(cfg["sampling"]["raw_max_kb"]) * 1024
    data = content.encode("utf-8", "ignore") if isinstance(content, str) else content
    truncated = len(data) > limit
    if truncated:
        data = data[:limit] + b"\n...[truncated by FareLens sampler]"
    path = _raw_dir(day) / name
    with open(path, "wb") as f:
        f.write(data)
    rel = path.relative_to(config.workspace_root())
    return str(rel) + ("（已截断）" if truncated else "")


def record(*, provider: str, label: str, kind: str, query, result,
           invocation: dict | None = None, extra: dict | None = None) -> str:
    """每平台每次采样结束必落一份。返回相对工作区的路径。"""
    extra = extra or {}
    now = datetime.now()
    day = now.strftime("%Y-%m-%d")
    hhmm = now.strftime("%H%M")
    d = samples_dir() / day
    d.mkdir(parents=True, exist_ok=True)

    fname = "%s__%s-%s__%s__%s.json" % (
        provider, _city_code(query.from_city), _city_code(query.to_city),
        query.dep_date, hhmm)
    path = d / fname

    fields_missing = sorted({f for o in result.offers for f in (o.extra.get("fields_missing") or [])})
    payload = {
        "run_id": now.strftime("%Y-%m-%dT%H:%M:%S"),
        "provider": provider,
        "label": label,
        "kind": kind,
        "query": query.to_dict(),
        "status": result.status,
        "status_detail": extra.get("status_detail") or result.status_detail,
        "elapsed_ms": result.elapsed_ms,
        "invocation": invocation or result.invocation or {},
        "parsed": {
            "offers": len(result.offers),
            "by_kind": _count_by_kind(result.offers),
            "dates": sorted({o.date for o in result.offers if o.date}),
            "fields_missing": fields_missing,
        },
        "raw_ref": extra.get("raw_ref", ""),
        "screenshot_ref": extra.get("screenshot_ref", ""),
        "error": result.error,
        "warnings": list(result.warnings),
        "env": extra.get("env") or {"headless": None, "logged_in": not getattr(result, "requires_login", False)},
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)

    _append_summary(day, now, payload)
    return str(path.relative_to(config.workspace_root()))


def _count_by_kind(offers) -> dict:
    out = {}
    for o in offers:
        out[o.kind] = out.get(o.kind, 0) + 1
    return out


SUMMARY_HEAD = """# 采样汇总 %s

> 每平台每次调用一行。给人维护者看：哪个平台在变慢、在报 parse_error、卡在登录墙。
> 明细 JSON 在同目录 `%s/`，保留 %d 天；本文件长期保留。

| 时间 | 平台 | 状态 | 条数 | 耗时 | 说明 |
|---|---|---|---|---|---|
"""


def _append_summary(day: str, now: datetime, payload: dict) -> None:
    cfg = config.load()
    path = samples_dir() / ("%s_summary.md" % day)
    keep = int(cfg["sampling"]["keep_days"])
    if not path.exists():
        path.write_text(SUMMARY_HEAD % (day, day, keep), encoding="utf-8")
    note = (payload.get("status_detail") or payload.get("error") or "").replace("|", "/")
    if len(note) > 80:
        note = note[:77] + "…"
    row = "| %s | %s %s | %s | %d | %.1fs | %s |\n" % (
        now.strftime("%H:%M:%S"), payload["label"], payload["provider"],
        payload["status"], payload["parsed"]["offers"],
        payload["elapsed_ms"] / 1000.0, note)
    with open(path, "a", encoding="utf-8") as f:
        f.write(row)


# ---------- 维护 ----------
def sweep(keep_days: int | None = None) -> list[str]:
    """删过期日目录（JSON），summary.md 与 raw/ 一并按日清理；返回被删目录。"""
    cfg = config.load()
    keep = int(cfg["sampling"]["keep_days"] if keep_days is None else keep_days)
    base = samples_dir(create=False)
    if not base.exists():
        return []
    cutoff = date.today() - timedelta(days=keep)
    removed = []
    for child in base.iterdir():
        if not child.is_dir() or child.name in ("raw",):
            continue
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", child.name):
            continue
        if date.fromisoformat(child.name) < cutoff:
            shutil.rmtree(child, ignore_errors=True)
            removed.append(child.name)
            old = base / ("%s_summary.md" % child.name)
            if old.exists():
                old.unlink()
    raw = base / "raw"
    if raw.exists():
        for f in raw.iterdir():
            try:
                if datetime.fromtimestamp(f.stat().st_mtime).date() < cutoff:
                    f.unlink()
            except OSError:
                pass
    return removed


def fail_state_path() -> Path:
    return samples_dir() / ".fail_state.json"


def load_fail_state() -> dict:
    p = fail_state_path()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_fail_state(state: dict) -> None:
    p = fail_state_path()
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
