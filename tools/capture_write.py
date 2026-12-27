#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""扩展采集落盘工具 —— 给「只能真浏览器才能查」的平台（携程 / 去哪儿 / 航司官网）。

先 validate() 再落盘，落完打印「最低到手价」便于当场对账。

写入：python tools/capture_write.py --provider qunar --from 广州 --to 成都 --date 2026-12-20 \
        --rows rows.json --prices-are bare --page-url "<采集页 URL>" --complete false --note "只读首屏"
查看：... --check （判断是否过期 / 行数 / 最低到手价）

rows.json 每行必填 carrier / dep / arr / price；选填 code / dep_point / arr_point /
discount / aircraft / refund / seat_class / seats_left（"无"/"售罄"/0 → 不参与比价）。
--prices-are 必填：bare=裸价（补机建燃油） / gross=已含税；不给就报错。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import capture, fmt, taxes               # noqa: E402
from core import normalize as nz                   # noqa: E402


def _load_rows(arg: str) -> list:
    if arg == "-":
        raw = sys.stdin.read()
    else:
        with open(arg, "r", encoding="utf-8") as f:
            raw = f.read()
    obj = json.loads(raw)
    rows = obj.get("rows") if isinstance(obj, dict) else obj
    if not isinstance(rows, list):
        raise SystemExit("rows 必须是数组，或 {\"rows\": [...]}")
    return rows


def _do_write(a) -> int:
    rows = _load_rows(a.rows)
    data = {
        "schema": capture.SCHEMA,          # 必须在 validate 之前给，save() 的 setdefault 赶不上
        "captured_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "prices_are": a.prices_are,
        "page_url": a.page_url or "",
        "browser": {"engine": "Edge", "backend": "extension", "headless": False},
        "rows": rows,
        "coverage": {"complete": (a.complete or "true").lower() != "false",
                    "note": a.note or ""},
    }
    try:
        warns = capture.validate(data)
    except ValueError as e:
        print("✗ 采集文件不合法：%s" % e, file=sys.stderr)
        print("  必填字段：carrier / dep / arr / price；prices_are 只能是 bare 或 gross",
              file=sys.stderr)
        return 2

    p = capture.save(data, a.provider, a.from_city, a.to_city, a.date,
                     tag=(a.airline or None))
    print("✓ 已落盘 %s（%d 行）" % (p, len(rows)))
    for w in warns:
        print("  ! %s" % w)

    dead = [i for i, r in enumerate(rows) if nz.seats_available(r.get("seats_left")) is False]
    if dead:
        print("  ! %d 行标为无票，比价时会被剔除（rows %s）" % (len(dead), ",".join(map(str, dead[:6]))))

    live = [r for r in rows if nz.seats_available(r.get("seats_left")) is not False]
    if a.prices_are == "bare":
        # 中转行逐段算税（采集只回总价、不带航段明细），直达行按单段算
        def _tax_of(r):
            return taxes.estimate_transfer(a.from_city, a.to_city,
                                           str(r.get("transfer_city") or ""))
        print("  口径：裸价 + 机建燃油（直达 %s；中转按中转城市逐段累加）= 到手价（估）"
              % taxes.estimate(a.from_city, a.to_city, 1)["total"])
        vals = []
        for r in live:
            v = nz.money(r.get("price"))
            if v is not None:
                vals.append((v + _tax_of(r)["total"], v))
        if vals:
            best = min(vals)
            print("  最低到手价：%s（裸价 %s；已按可售行算）"
                  % (fmt.money_str(best[0]), fmt.money_str(best[1])))
    else:
        vals = [nz.money(r.get("price")) for r in live]
        vals = [v for v in vals if v is not None]
        if vals:
            print("  口径：已含税，最低到手价：%s（已按可售行算）" % fmt.money_str(min(vals)))
    print("  下一步：python cli.py --from %s --to %s --date %s"
          % (a.from_city, a.to_city, a.date))
    return 0


def _do_check(a) -> int:
    if a.airline:
        got = next((x for x in capture.load_all(a.provider, a.from_city, a.to_city,
                                                a.date, tags=[a.airline])), None)
        got = got or {"found": False, "data": None, "path": None, "age_min": None,
                      "stale": False, "reason": "没有采集文件"}
    else:
        got = capture.load(a.provider, a.from_city, a.to_city, a.date)
    if not got["found"] or not got["data"]:
        print("○ 没有采集：%s" % (got["reason"] or "无文件"))
        print("  → %s" % capture.dir_path())
        return 1
    d = got["data"]
    print("文件：%s" % got["path"])
    print("采集时间：%s（%.0f 分钟前）" % (d.get("captured_at") or "—", got["age_min"] or 0))
    print("状态：%s" % ("过期，不参与比价" if got["stale"] else "有效"))
    print("口径：%s / %d 行 / 完整=%s"
          % (d.get("prices_are"), len(d.get("rows") or []),
             (d.get("coverage") or {}).get("complete")))
    try:
        for w in capture.validate(d):
            print("  ! %s" % w)
    except ValueError as e:
        print("  ✗ %s" % e)
    return 0 if not got["stale"] else 1


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--provider", required=True)
    ap.add_argument("--from", dest="from_city", required=True)
    ap.add_argument("--to", dest="to_city", required=True)
    ap.add_argument("--date", required=True)
    ap.add_argument("--rows", help="rows.json 路径，或 - 从 stdin 读")
    ap.add_argument("--prices-are", dest="prices_are", choices=["bare", "gross"])
    ap.add_argument("--page-url", dest="page_url", default="")
    ap.add_argument("--complete", dest="complete", default="true")
    ap.add_argument("--note", default="")
    ap.add_argument("--airline", default="",
                    help="同一平台下多家航司时区分用（如 airline_site 的 jd/9c/eu/8l/9air）")
    ap.add_argument("--check", action="store_true", help="只看最新一份，不写入")
    a = ap.parse_args()

    if a.check:
        return _do_check(a)
    if not a.rows:
        ap.error("写入需要 --rows；只看状态请加 --check")
    if not a.prices_are:
        ap.error("必须显式给 --prices-are bare|gross（口径不许猜）")
    return _do_write(a)


if __name__ == "__main__":
    sys.exit(main())
