#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""业务历史（SPEC §9.1）—— 给人看的、可以手改的 Markdown。

维度：航线 × 出发日。目录 tools/.ticket_history/<出发>-<到达>.md
读者：你。所以格式必须一眼能读、能手写、能 diff，不许上 JSON。

同时承担 2b「近 7 天历史走势」的数据源：去哪儿趋势图不可用时（P2 未接入），
用这里的历史记录（同一出发日在不同查询时点的最低价）画走势，并如实标注来源。
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from pathlib import Path

from core import config

ENTRY_RE = re.compile(r"^## (.+?) ｜ 查询出发日 (\d{4}-\d{2}-\d{2})\s*$", re.M)


def path_of(from_city: str, to_city: str) -> Path:
    d = config.dir_path("history_dir")
    return d / ("%s-%s.md" % (from_city.strip(), to_city.strip()))


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def ensure_header(path: Path, from_city: str, to_city: str) -> None:
    if path.exists():
        return
    path.write_text("# %s → %s\n\n" % (from_city, to_city), encoding="utf-8")


def render_entry(e: dict) -> str:
    """按 §9.1 的版式生成一条记录。字段缺就写 —，不编造。"""
    lines = ["## %s ｜ 查询出发日 %s" % (e["query_time"], e["dep_date"])]

    f = e.get("flight") or {}
    if f.get("price") is not None:
        extra = "，".join(x for x in [
            f.get("code", ""),
            ("%s→%s" % (f["dep"], f["arr"])) if f.get("dep") and f.get("arr") else "",
            f.get("transfer", ""),
            f.get("price_note", ""),
        ] if x)
        lines.append("- 机票最低：¥%d（%s）" % (round(f["price"]), extra))
    else:
        lines.append("- 机票最低：—（%s）" % (f.get("reason") or "本次没取到"))

    r = e.get("rail") or {}
    if r.get("price") is not None:
        lines.append("- 高铁最低：¥%d（%s %s）" % (round(r["price"]), r.get("code", ""),
                                                 r.get("seat", "")))
    else:
        lines.append("- 高铁最低：—（%s）" % (r.get("reason") or "本次没取到"))

    plat = e.get("platforms") or {}
    if plat:
        lines.append("- 各平台：" + " ／ ".join(
            "%s %s" % (k, ("¥%d" % round(v)) if isinstance(v, (int, float)) else "—")
            for k, v in plat.items()))

    win = e.get("window") or {}
    if win:
        lines.append("- 前后三天：" + " ／ ".join(
            "%s %s" % (d[5:], ("¥%d" % round(p)) if p else "—")
            for d, p in sorted(win.items())))

    if e.get("price_basis"):
        lines.append("- 口径：%s" % e["price_basis"])
    lines.append("- 结论：%s" % (e.get("conclusion") or "—"))
    lines.append("- 备注：%s" % (e.get("note") or "（可自行填写）"))
    return "\n".join(lines) + "\n"


def append_entry(e: dict) -> Path:
    p = path_of(e["from_city"], e["to_city"])
    ensure_header(p, e["from_city"], e["to_city"])
    with open(p, "a", encoding="utf-8") as f:
        f.write("\n" if f.tell() else "\n\n")
        f.write(render_entry(e))
    return p


def parse_entries(text: str) -> list[dict]:
    out = []
    marks = list(ENTRY_RE.finditer(text))
    for i, m in enumerate(marks):
        body = text[m.end(): marks[i + 1].start() if i + 1 < len(marks) else len(text)]
        e = {"query_time": m.group(1).strip(), "dep_date": m.group(2),
             "flight_price": None, "rail_price": None, "window": {}, "platforms": {},
             "conclusion": "", "basis": ""}
        mf = re.search(r"^- 机票最低：[—\s]*¥?([\d.]+)", body, re.M)
        if mf:
            e["flight_price"] = float(mf.group(1))
        mr = re.search(r"^- 高铁最低：[—\s]*¥?([\d.]+)", body, re.M)
        if mr:
            e["rail_price"] = float(mr.group(1))
        mw = re.search(r"^- 前后三天：(.+)$", body, re.M)
        if mw:
            for seg in mw.group(1).split("／"):
                mm = re.match(r"\s*(\d{2}-\d{2})\s*¥?([\d.]+)", seg.strip())
                if mm:
                    e["window"]["%s-%s" % (e["dep_date"][:4], mm.group(1))] = float(mm.group(2))
        mp = re.search(r"^- 各平台：(.+)$", body, re.M)
        if mp:
            for seg in mp.group(1).split("／"):
                mm = re.match(r"\s*(\S+)\s+¥?([\d.]+)", seg.strip())
                if mm:
                    e["platforms"][mm.group(1)] = float(mm.group(2))
        mb = re.search(r"^- 口径：(.+)$", body, re.M)
        if mb:
            e["basis"] = mb.group(1).strip()
        mc = re.search(r"^- 结论：(.+)$", body, re.M)
        if mc:
            e["conclusion"] = mc.group(1).strip()
        out.append(e)
    return out


def read_entries(from_city: str, to_city: str) -> list[dict]:
    return parse_entries(_read(path_of(from_city, to_city)))


def recent_series(from_city: str, to_city: str, dep_date: str, lead_days: int = 7,
                  basis: str = "到手价") -> dict:
    """2b：同一出发日、近 N 天内每次查询的最低价 → {series, skipped, total}。

    口径不同（旧记录是裸价、新记录是到手价）**不能混着画**——混了就是造假走势，
    所以按 basis 过滤，并把被排除的条数报出来，让报告如实标注。
    """
    cutoff = date.today() - timedelta(days=max(1, lead_days))
    rows, skipped = [], 0
    for e in read_entries(from_city, to_city):
        if e["dep_date"] != dep_date or e["flight_price"] is None:
            continue
        try:
            ts = datetime.strptime(e["query_time"], "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        if ts.date() < cutoff:
            continue
        if basis and basis not in (e.get("basis") or ""):
            skipped += 1
            continue
        rows.append({"ts": e["query_time"], "price": e["flight_price"]})
    rows.sort(key=lambda r: r["ts"])
    return {"series": rows, "skipped": skipped, "total": len(rows) + skipped}


def latest_for_dep_date(from_city: str, to_city: str, dep_date: str) -> dict | None:
    """取该出发日最近一条记录（用于「比上次涨/降了多少」）。"""
    rows = [e for e in read_entries(from_city, to_city) if e["dep_date"] == dep_date]
    return rows[-1] if rows else None


def price_delta(from_city: str, to_city: str, dep_date: str, current_price: float | None,
                drop_min: float = 30, rise_min: float = 50,
                basis: str = "到手价") -> dict:
    """「对比上次」提示（借鉴 alert 去抖：小波动不喊，别天天报回涨）。

    三条规矩：
    1. 只跟**今天之前**的记录比 —— 同一天连查三次不会拿自己跟自己比。
    2. 口径必须一致（默认只认同「到手价」记录），否则那是假涨跌。
    3. 降幅 < drop_min、涨幅 < rise_min 一律判「基本持平」，不制造噪音。

    返回 {available, prev_ts, prev_price, delta, kind, text, days, high, low}
    kind: first（无可比）| drop | rise | flat
    """
    if current_price is None:
        return {"available": False, "kind": "first", "delta": None,
                "text": "本次没取到机票价，无法比价"}

    today = date.today()
    best = None
    for e in read_entries(from_city, to_city):
        if e["dep_date"] != dep_date or e["flight_price"] is None:
            continue
        if basis and basis not in (e.get("basis") or ""):
            continue
        try:
            ts = datetime.strptime(e["query_time"], "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        if ts.date() >= today:          # 今天及以后的记录都不算「上次」
            continue
        if best is None or ts > best[0]:
            best = (ts, e["flight_price"], e["query_time"])

    # 近 N 天内该出发日的历史区间（>=2 个不同日期才给，否则明显是同一批采样）
    rows = [e for e in read_entries(from_city, to_city)
            if e["dep_date"] == dep_date and e["flight_price"] is not None
            and (not basis or basis in (e.get("basis") or ""))]
    days = len({e["query_time"][:10] for e in rows})
    high = max((e["flight_price"] for e in rows), default=None)
    low = min((e["flight_price"] for e in rows), default=None)

    if best is None:
        return {"available": False, "kind": "first", "delta": None,
                "prev_ts": "", "prev_price": None,
                "text": "首次记录该出发日，暂无可比", "days": days,
                "high": high, "low": low}

    ts, prev, prev_ts = best
    diff = current_price - prev
    cur_s = "¥%d" % round(current_price)
    prev_s = "¥%d" % round(prev)
    day_s = ts.strftime("%m-%d %H:%M")

    if diff <= -drop_min:
        kind, text = "drop", "较上次（%s）降 ¥%d：现 %s，此前 %s" % (
            day_s, round(-diff), cur_s, prev_s)
    elif diff >= rise_min:
        kind, text = "rise", "较上次（%s）回涨 ¥%d：现 %s，此前 %s" % (
            day_s, round(diff), cur_s, prev_s)
    else:
        kind, text = "flat", "较上次（%s）基本持平（%+d，未过 ¥%d/¥%d 阈值）" % (
            day_s, round(diff), round(drop_min), round(rise_min))

    return {"available": True, "kind": kind, "delta": round(diff, 1),
            "prev_ts": prev_ts, "prev_price": prev, "text": text,
            "days": days, "high": high, "low": low}
