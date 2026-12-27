#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""飞猪机票（P1 主力源）—— providers/fliggy.py

平台知识全部关在本文件里：CLI 参数、返回体结构、体验模式提示、深链字段。
改飞猪只动这一个文件（§3.2 规则 1）。

接口：`flyai search-flight`（阿里官方 CLI，体验模式免 Key）
  --origin / --destination / --dep-date / --dep-date-start / --dep-date-end
  --journey-type 1=直达 2=中转

能力边界（实测 2026-12-10）：
- 单日查：全字段（航班号+航司+起降+航站楼+时长+舱位+余座+精确价+中转+深链）
- 日期范围查：只回 ~10 条，是**抽样不是全集**（§2.4）→ 目标日必须单日查
- 体验模式带 systemMessage「部分结果受限」，必须如实标注
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import config, normalize as nz, taxes              # noqa: E402
from providers.base import (                                  # noqa: E402
    BLOCKED, EMPTY, ERROR, OK, Offer, Provider, ProviderResult, Query, run_standalone,
)

EXPERIENCE_HINT = "体验模式"
FIELD_MISSING = ["baggage", "refund"]
class RiskBlocked(RuntimeError):
    """飞猪风控拦截（403 / risk control）：不是配置错，退避后会自动恢复。"""


PROMO_NOTE = "飞猪报价为券后裸价（需在飞猪领券），到手价已补机建+燃油估算"


class FliggyProvider(Provider):
    name = "fliggy"
    label = "飞猪"
    kind = "flight"
    requires_login = False
    enabled = True

    # ---- 执行层（唯一的进程边界） ----
    def _exe(self) -> str:
        cfg = config.load()
        cand = (cfg.get("fliggy", {}).get("exe") or os.environ.get("FLYAI_EXE") or "").strip()
        if cand and os.path.exists(cand):
            return cand
        for name in ("flyai", "flyai.cmd", "flyai.exe", "flyai.ps1"):
            p = shutil.which(name)
            if p:
                return p
        raise RuntimeError("找不到 flyai CLI。安装：npm i -g @fly-ai/flyai-cli")

    _last_call = 0.0

    def _run(self, args: list[str], timeout: int = 60) -> tuple[int, str, str]:
        # 主动限速：飞猪对突发访问有风控（403 risk control），宁可慢一点也别被封
        gap = float(config.load().get("fliggy", {}).get("min_interval_s", 1.5))
        wait = gap - (time.time() - FliggyProvider._last_call)
        if wait > 0:
            time.sleep(wait)
        FliggyProvider._last_call = time.time()
        exe = self._exe()
        cmd = [exe] + args
        if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
            cmd = ["cmd", "/c"] + cmd
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
        out = p.stdout.decode("utf-8", "ignore")
        err = p.stderr.decode("utf-8", "ignore")
        return p.returncode, out, err

    def _search(self, origin: str, dest: str, *, date: str = "", start: str = "",
                end: str = "", cabin: str = "economy", journey: int = 0,
                timeout: int = 60) -> dict:
        args = ["search-flight", "--origin", origin, "--destination", dest,
                "--seat-class-name", cabin]
        if date:
            args += ["--dep-date", date]
        if start and end:
            args += ["--dep-date-start", start, "--dep-date-end", end]
        if journey:
            args += ["--journey-type", str(journey)]

        # 飞猪体验模式有 QPS 限制：429 退避重试，不要一次并发打满
        last = ""
        for attempt in range(3):
            rc, out, err = self._run(args, timeout=timeout)
            if rc == 0 and out.strip():
                break
            last = (err or out or "").strip()
            if "429" in last or "rate limit" in last.lower():
                time.sleep(3.0 * (attempt + 1))
                continue
            if "403" in last or "risk control" in last.lower() or "abnormal access" in last.lower():
                # 风控不是 Key 问题：短退避一次，仍拦就交给主流程按「风控」标注（§8）
                if attempt == 0:
                    time.sleep(8.0)
                    continue
                raise RiskBlocked(last[:200])
            break
        if rc != 0 and not out.strip():
            raise RuntimeError("flyai 退出码 %d：%s" % (rc, last[:300]))
        try:
            data = json.loads(out)
        except Exception:
            raise RuntimeError("flyai 返回非 JSON：%s" % (out[:200] or last[:200]))
        if data.get("status") not in (0, None):
            raise RuntimeError("flyai 业务错误：%s" % (data.get("message") or data))
        return data

    # ---- 解析层：itemList → Offer ----
    def _offers_of(self, data: dict, want_date: str = "", kind: str = "flight") -> list[Offer]:
        out = []
        for it in (data.get("data") or {}).get("itemList") or []:
            journeys = it.get("journeys") or []
            if not journeys:
                continue
            j = journeys[0]
            segs = j.get("segments") or []
            if not segs:
                continue
            first, last = segs[0], segs[-1]
            dep_date = (first.get("depDateTime") or "")[:10] or want_date
            bare = nz.money(it.get("ticketPrice"))
            # 飞猪只给券后裸票价：补机建 + 燃油才是到手价（见 core/taxes.py）
            # 必须**逐段**算：中转两段各按各的距离取燃油档，全程距离×段数会算高
            pairs = [(s.get("depCityName", ""), s.get("arrCityName", "")) for s in segs]
            if len([1 for a, b in pairs if a and b]) != len(pairs):
                pairs = [(first.get("depCityName", ""), last.get("arrCityName", ""))] * len(segs)
            tax = taxes.estimate_itinerary(pairs)
            price = round(bare + tax["total"], 2) if bare is not None else None
            codes = [s.get("marketingTransportNo", "") for s in segs]
            o = Offer(
                provider=self.name,
                kind=kind,
                date=dep_date,
                code="+".join(c for c in codes if c),
                carrier=nz.carrier_norm(first.get("marketingTransportName", "")),
                dep_city=first.get("depCityName", "") or "",
                arr_city=last.get("arrCityName", "") or "",
                dep_time=nz.hm(first.get("depDateTime", "")),
                arr_time=nz.hm(last.get("arrDateTime", "")),
                dep_point=nz.short_point(first.get("depStationName", ""), first.get("depTerm", "")),
                arr_point=nz.short_point(last.get("arrStationName", ""), last.get("arrTerm", "")),
                duration_min=nz.duration_min(j.get("totalDuration") or it.get("totalDuration")),
                price=price,
                price_note="含机建+燃油(估)",
                seat_class=first.get("seatClassName", "") or "经济舱",
                seats_left=nz.seats_text(first.get("quantity", "")),
                transfer_city=first.get("arrCityName", "") if len(segs) > 1 else "",
                segments=[{"code": s.get("marketingTransportNo", ""),
                           "dep": nz.hm(s.get("depDateTime", "")),
                           "arr": nz.hm(s.get("arrDateTime", "")),
                           "dep_city": s.get("depCityName", ""),
                           "arr_city": s.get("arrCityName", ""),
                           "airport": nz.short_point(s.get("depStationName", ""), s.get("depTerm", "")),
                           "dep_point": nz.short_point(s.get("depStationName", ""), s.get("depTerm", "")),
                           "arr_point": nz.short_point(s.get("arrStationName", ""), s.get("arrTerm", "")),
                           "carrier": nz.carrier_norm(s.get("marketingTransportName", ""))}
                          for s in segs],
                deep_link=(it.get("jumpUrl") or "").replace("&amp;", "&"),
                raw_price=str(it.get("ticketPrice", "")),
                extra={"tags": it.get("tags") or [], "journey_type": j.get("journeyType", ""),
                       "transfer_min": nz.duration_min(j.get("transferDuration")) if j.get("transferDuration") else 0,
                       "bare_price": bare, "tax": tax["total"], "tax_detail": tax,
                       "fields_missing": FIELD_MISSING},
            )
            if nz.next_day_flag(o.dep_time, o.arr_time):
                o.arr_time += "+1"
            if o.price is None:
                o.warnings.append("价格字段缺失")
            # 实测 2026-12-13 广州→香格里拉：联程票 ticketPrice（350/350/350）逐条等于**首段**票价
            # （广州→成都 ZH9443/3U6710/HU7151 各自 350），同一天另两条组合却报 500/730，无法自洽。
            # 结论：联程 ticketPrice 不可当全程价，必须分腿核价后再给用户。
            if len(segs) > 1:
                o.warnings.append("联程价可能只含首段票价（实测 350=广州→成都单段价），"
                                  "下单前按分腿核价")
            out.append(o)
        return out

    def _calendar_offers(self, q: Query, warnings: list[str]) -> list[Offer]:
        """2a 未来低价日历：飞猪抽样（每段 ~10 条，标注抽样非全集）。"""
        cfg = config.load()
        if q.calendar_days <= 0:
            return []
        chunk = max(3, int(cfg.get("fliggy", {}).get("calendar_chunk_days", 10)))
        days = q.calendar_dates()
        out, sampled_days = [], 0
        for i in range(0, len(days), chunk):
            seg = days[i:i + chunk]
            try:
                data = self._search(q.from_city, q.to_city, start=seg[0], end=seg[-1],
                                    cabin=q.cabin, timeout=60)
            except Exception as e:
                warnings.append("日历抽样 %s~%s 失败：%s" % (seg[0], seg[-1], e))
                continue
            rows = [o for o in self._offers_of(data) if o.price is not None]
            if data.get("systemMessage"):
                _note_experience(data, warnings)
            by_day: dict[str, list] = {}
            for o in rows:
                by_day.setdefault(o.date, []).append(o)
            for day, day_rows in by_day.items():
                sampled_days += 1
                direct = [o for o in day_rows if not o.transfer_city]
                pool = direct or day_rows          # 优先直达，只有中转时才用中转价
                cheapest = min(pool, key=lambda o: o.price)
                out.append(Offer(
                    provider=self.name, kind="calendar", date=day,
                    price=cheapest.price, price_note="含机建+燃油(估)", seat_class="经济舱",
                    extra={"sampled_rows": len(pool), "direct": bool(direct),
                           "source": "range-sample",
                           "bare_price": (cheapest.extra or {}).get("bare_price"),
                           "tax": (cheapest.extra or {}).get("tax"),
                           "fields_missing": ["code", "times"],
                           "note": "只有抽样最低价，无航班明细，不编造时刻"},
                ))
        if out:
            warnings.append("2a 低价日历为飞猪抽样（%d 天有价，非全量），目标日以单日精确查为准"
                            % sampled_days)
        return out

    # ---- 主入口 ----
    def fetch(self, q: Query) -> ProviderResult:
        cfg = config.load()
        timeout = int(config.provider_conf("fliggy", cfg).get("timeout_s", 120))
        warnings: list[str] = []
        offers: list[Offer] = []
        fallback = EMPTY if self.enabled else "disabled"

        try:
            data = self._search(q.from_city, q.to_city, date=q.dep_date,
                               cabin=q.cabin, timeout=timeout)
        except RiskBlocked as e:
            return ProviderResult(provider=self.name, label=self.label, kind=self.kind,
                                  status=BLOCKED,
                                  status_detail="飞猪风控拦截：%s" % str(e)[:120],
                                  warnings=["飞猪被风控：本次跳过本平台，其他平台照常出结果；"
                                            "过几分钟再跑即可恢复"],
                                  invocation={"type": "cli", "cmd": "flyai search-flight"})
        except Exception as e:
            return ProviderResult(provider=self.name, label=self.label, kind=self.kind,
                                  status=ERROR, error=str(e),
                                  status_detail="飞猪单日查询失败",
                                  invocation={"type": "cli", "cmd": "flyai search-flight"})
        if data.get("systemMessage"):
            _note_experience(data, warnings)
        warnings.append(PROMO_NOTE)
        target = self._offers_of(data, q.dep_date)
        offers.extend(target)

        # 第三块：目标日 ±N 天，每天单日查（范围查只回抽样，不能用）
        if q.window > 0:
            others = [d for d in q.dates() if d != q.dep_date]
            workers = int(config.load().get("fliggy", {}).get("window_workers", 2))

            def one(day: str):
                try:
                    d = self._search(q.from_city, q.to_city, date=day, cabin=q.cabin,
                                     timeout=timeout)
                    return day, self._offers_of(d, day), None
                except Exception as e:            # 单天失败不影响其他天
                    return day, [], str(e)

            with ThreadPoolExecutor(max_workers=workers) as ex:
                for day, rows, err in ex.map(one, others):
                    if err:
                        warnings.append("%s 机票查不到：%s" % (day, err))
                    offers.extend(rows)

        # 2a 低价日历
        offers.extend(self._calendar_offers(q, warnings))

        offers = nz.dedupe(self.stamp(offers))
        status = OK if offers else fallback
        detail = ""
        if status == EMPTY:
            detail = "飞猪没有返回任何报价（可能航线无票或抽样未覆盖）"
        if any("价格字段缺失" in w for o in offers for w in o.warnings):
            warnings.append("部分报价无价格字段，已保留时刻但价格列标 —")
        return ProviderResult(
            provider=self.name, label=self.label, kind=self.kind, status=status,
            status_detail=detail, offers=offers, warnings=warnings,
            invocation={"type": "cli", "cmd": "flyai search-flight",
                        "args": {"origin": q.from_city, "destination": q.to_city,
                                 "date": q.dep_date, "window": q.window,
                                 "calendar_days": q.calendar_days}},
        )


def _note_experience(data: dict, warnings: list[str]) -> None:
    msg = str(data.get("systemMessage") or "")
    if EXPERIENCE_HINT in msg and not any("体验模式" in w for w in warnings):
        warnings.append("飞猪体验模式：部分结果可能受限（抽样非全集，需正式 Key 解锁）")


if __name__ == "__main__":
    sys.exit(run_standalone(FliggyProvider()))
