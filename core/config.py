#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""配置与路径解析。

唯一职责：把「配置 + 目录」这件事收敛到一处，别的模块不自己拼路径。
配置优先级：显式参数 > 环境变量 TICKET_WORKSPACE > config.json 的 workspace > 由技能目录反推工作区根。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
CONFIG_PATH = SKILL_DIR / "config.json"

DEFAULTS = {
    "workspace": None,
    "defaults": {"from_city": "广州", "adults": 1, "cabin": "economy",
                 "window": 3, "lead_days": 7, "calendar_days": 30},
    "paths": {"history_dir": "tools/.ticket_history",
              "samples_dir": "tools/.ticket_samples",
              "reports_dir": "tools/.ticket_reports"},
    "providers": {"fliggy": {"enabled": True, "timeout_s": 120},
                  "rail12306": {"enabled": True, "timeout_s": 180},
                  "tongcheng_calendar": {"enabled": False, "timeout_s": 45, "endpoint": ""},
                  "qunar": {"enabled": False, "timeout_s": 90},
                  "ctrip": {"enabled": False, "timeout_s": 90},
                  "meituan": {"enabled": False, "timeout_s": 180,
                              "backend": "ht_ai", "token_env": "MEITUAN_HT_TOKEN"},
                  "airline_site": {"enabled": False, "timeout_s": 90}},
    "degrade": {"max_consecutive_failures": 3},
    "pricing": {"cross_source_warn_pct": 5},
    "score": {"airport_overhead_min": 120, "station_overhead_min": 40,
              "city_transfer_min": 0, "time_value_per_min": 1.0},
    "sampling": {"keep_days": 30, "raw_max_kb": 200},
    "fliggy": {"exe": "", "calendar_chunk_days": 10, "window_single_day": True},
    "rail12306": {"price_lookup_limit": 10, "price_workers": 4, "station_cache_days": 7},
}


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load(refresh: bool = False) -> dict:
    global _CACHE
    if not refresh and _CACHE is not None:
        return _CACHE
    raw = {}
    if CONFIG_PATH.exists():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception as e:
            raise SystemExit("config.json 解析失败：%s" % e)
    _CACHE = _deep_merge(DEFAULTS, raw)
    return _CACHE


_CACHE: dict | None = None


def workspace_root(cfg: dict | None = None) -> Path:
    cfg = cfg or load()
    for cand in (cfg.get("workspace"), os.environ.get("TICKET_WORKSPACE")):
        if cand:
            p = Path(cand).expanduser()
            if p.is_dir():
                return p.resolve()
    # .workbuddy/skills/<skill>/providers/../.. → 工作区根
    root = SKILL_DIR.parents[2].resolve()
    try:
        home = Path.home().resolve()
    except Exception:
        home = None
    # 用户级安装（~/.workbuddy/skills/<skill>）反推出来是用户主目录：
    # 别把数据撒进 ~/tools，统一收到 ~/WorkBuddy/ticket_lookup 下
    if home is not None and root == home:
        root = root / "WorkBuddy" / "ticket_lookup"
        root.mkdir(parents=True, exist_ok=True)
    return root


def dir_path(key: str, cfg: dict | None = None, create: bool = True) -> Path:
    cfg = cfg or load()
    p = Path(cfg["paths"][key])
    if not p.is_absolute():
        p = workspace_root(cfg) / p
    if create:
        p.mkdir(parents=True, exist_ok=True)
    return p


def provider_conf(name: str, cfg: dict | None = None) -> dict:
    cfg = cfg or load()
    return cfg.get("providers", {}).get(name, {})
