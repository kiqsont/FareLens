#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""扩展采集落盘 —— 给「只能真浏览器才能查」的平台用。

为什么需要这一层：
携程/航司官网这类平台，脚本层（Playwright + 无头）一律吃 `432 whaleguard` 或校验页，
**只有用户那只真 Edge（扩展驱动）才拿得到数据**。而脚本抓不到扩展会话，
所以流程拆成两段：

    agent 用扩展采一次  →  落一份 capture JSON  →  cli.py 正常读它出报告

这一层的职责就是中间的「落盘 + 取用 + 过期判定」，不碰平台知识：

- 文件名约定 `tools/.ticket_samples/extension/<provider>__<FROM>-<TO>__<date>__<HHMM>.json`
- 取用时按 (provider, 城市对, 出发日) 找最新的，超过 `capture_ttl_min` 视为过期
- **过期就说过期**，绝不拿旧价当现价（价格是库存驱动的，差半小时就可能差 100 元）
- `prices_are` 必须写明 `bare`（裸价，需补机建燃油）或 `gross`（已含税），
  这是飞猪那次「列表 360、结算 600」的教训
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from core import config

SCHEMA = 1
ALLOWED_PRICE_BASIS = ("bare", "gross")

# 采集策略（SKILL / README / 报告共用同一口径，改这里只改一处）
POLICY_NOTE = (
    "采集策略：携程 / 去哪儿默认自动采集（真实 Edge 扩展抓当前列表并落盘，查询前无未过期采集时执行）；"
    "航司官网默认不采集，可按需触发采集（触发前会先向用户说明）；"
    "美团仅在配置 MEITUAN_HT_TOKEN 时参与比价，未配置时会说明跳过原因。"
)


def dir_path() -> Path:
    d = config.dir_path("samples_dir") / "extension"
    d.mkdir(parents=True, exist_ok=True)
    return d


def name_for(provider: str, from_city: str, to_city: str, dep_date: str,
             stamp: str | None = None, tag: str | None = None) -> str:
    """`<provider>__<FROM>-<TO>__<date>__<HHMM>[__<tag>].json`

    tag 放在最后，是为了让 `provider__FROM-TO__date__` 这个前缀不变 ——
    老的 `load()`（取最新一份）照样能用；`load_all()` 靠 tag 区分同一平台下的多家航司。
    """
    from core import normalize as nz
    stamp = stamp or datetime.now().strftime("%H%M")
    tail = ("__%s" % tag) if tag else ""
    return "%s__%s-%s__%s__%s%s.json" % (
        provider, nz.city_iata(from_city), nz.city_iata(to_city), dep_date, stamp, tail)


def save(data: dict, provider: str, from_city: str, to_city: str,
         dep_date: str, tag: str | None = None) -> Path:
    p = dir_path() / name_for(provider, from_city, to_city, dep_date, tag=tag)
    data.setdefault("schema", SCHEMA)
    if tag:
        data.setdefault("airline", tag)
    data["saved_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def _age_min(captured_at: str) -> float | None:
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            ts = datetime.strptime(captured_at, fmt)
            return (datetime.now() - ts).total_seconds() / 60.0
        except ValueError:
            continue
    return None


def load(provider: str, from_city: str, to_city: str, dep_date: str,
         max_age_min: int | None = None) -> dict:
    """找最新一份 capture。

    返回 {found, data, path, age_min, stale, reason}
    —— 不抛异常：调用方要能把「没有 / 过期」分别说清楚。
    """
    from core import normalize as nz
    ttl = max_age_min
    if ttl is None:
        ttl = int((config.load().get("capture") or {}).get("ttl_min", 120))
    prefix = "%s__%s-%s__%s__" % (provider, nz.city_iata(from_city),
                                  nz.city_iata(to_city), dep_date)
    files = sorted(dir_path().glob(prefix + "*.json"),
                   key=lambda p: p.stat().st_mtime)
    if not files:
        return {"found": False, "data": None, "path": None, "age_min": None,
                "stale": False, "reason": "没有采集文件"}
    p = files[-1]
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        return {"found": False, "data": None, "path": p, "age_min": None,
                "stale": False, "reason": "采集文件解析失败：%s" % str(e)[:80]}
    age = _age_min(str(data.get("captured_at") or ""))
    if age is None:
        age = (datetime.now() - datetime.fromtimestamp(p.stat().st_mtime)).total_seconds() / 60
    stale = age > ttl
    reason = "采集已过期（%.0f 分钟前，上限 %d 分钟）" % (age, ttl) if stale else ""
    return {"found": True, "data": data, "path": p, "age_min": round(age, 1),
            "stale": stale, "reason": reason}


def _tag_of(path: Path, prefix: str) -> str:
    """从文件名尾巴取 tag：`...__2201__jd.json` → `jd`；老文件没有 tag → ''。"""
    stem = path.name[:-5] if path.name.endswith(".json") else path.name
    tail = stem[len(prefix):]
    parts = tail.split("__")
    return parts[1] if len(parts) > 1 else ""


def load_all(provider: str, from_city: str, to_city: str, dep_date: str,
             max_age_min: int | None = None, tags: list[str] | None = None) -> list[dict]:
    """同一平台下多家航司：每个 tag 取最新一份。

    返回 [{tag, found, data, path, age_min, stale, reason}, ...]
    —— 只回传 tags 里点名的（没点名就回传文件里出现过的全部 tag）。
    """
    from core import normalize as nz
    ttl = max_age_min
    if ttl is None:
        ttl = int((config.load().get("capture") or {}).get("ttl_min", 120))
    prefix = "%s__%s-%s__%s__" % (provider, nz.city_iata(from_city),
                                  nz.city_iata(to_city), dep_date)
    newest: dict[str, Path] = {}
    for p in sorted(dir_path().glob(prefix + "*.json"), key=lambda x: x.stat().st_mtime):
        newest[_tag_of(p, prefix)] = p          # 后写的覆盖先写的 → 同 tag 留最新
    want = list(tags) if tags else list(newest)
    out = []
    for tag in want:
        p = newest.get(tag)
        if not p:
            out.append({"tag": tag, "found": False, "data": None, "path": None,
                        "age_min": None, "stale": False, "reason": "没有采集文件"})
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            out.append({"tag": tag, "found": False, "data": None, "path": p,
                        "age_min": None, "stale": False,
                        "reason": "采集文件解析失败：%s" % str(e)[:80]})
            continue
        age = _age_min(str(data.get("captured_at") or ""))
        if age is None:
            age = (datetime.now() - datetime.fromtimestamp(p.stat().st_mtime)).total_seconds() / 60
        stale = age > ttl
        out.append({"tag": tag, "found": True, "data": data, "path": p,
                    "age_min": round(age, 1), "stale": stale,
                    "reason": ("采集已过期（%.0f 分钟前，上限 %d 分钟）" % (age, ttl)) if stale else ""})
    return out


def validate(data: dict) -> list[str]:
    """返回警告列表；结构性错误抛 ValueError（宁可报错，也不要带着坏数据出报告）。"""
    if not isinstance(data, dict):
        raise ValueError("采集文件不是对象")
    if int(data.get("schema") or 0) != SCHEMA:
        raise ValueError("采集文件 schema 不是 %d（可能来自旧版）" % SCHEMA)
    basis = data.get("prices_are")
    if basis not in ALLOWED_PRICE_BASIS:
        raise ValueError("prices_are 必须是 %s，当前 %r"
                         % "/".join(ALLOWED_PRICE_BASIS), basis)
    rows = data.get("rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError("rows 为空")
    warns, no_code = [], []
    for i, r in enumerate(rows):
        for k in ("carrier", "dep", "arr", "price"):
            if r.get(k) in (None, ""):
                raise ValueError("rows[%d] 缺字段 %s" % (i, k))
        if not r.get("code"):
            no_code.append(i)
    if no_code:
        warns.append("%d 条无航班号（rows %s），按「航司+起飞」匹配"
                     % (len(no_code), ",".join(str(i) for i in no_code[:6])
                        + ("…" if len(no_code) > 6 else "")))
    cov = data.get("coverage") or {}
    if cov.get("complete") is False:
        warns.append("采集不完整：%s" % (cov.get("note") or "只采到部分行"))
    return warns
