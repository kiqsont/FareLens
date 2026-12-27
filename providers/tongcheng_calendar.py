#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同程机票（P1，浏览器采样）—— providers/tongcheng_calendar.py

> 文件名沿用 SPEC §12 的 `tongcheng_calendar.py`；能力已从「低价日历」扩到
> **航班列表 + 全月低价日历**（2026-12-10 实测：同程行程页一次给了两样）。

平台知识全在本文件：
- 入口：`/flights/itinerary/oneway/{FROM}-{TO}?date=&from=&to=...`（无需登录、无签名、纯 GET）
- 行选择器：`.flight-item`，innerText 形如
  `新海航｜首都航空JD5161 空客320(中) 07:50 白云机场T3 2h15m 10:05 天府机场T2 ¥360起 1.8折经济舱 选择`
- 日历：页面上的 `MM-DD 周X ¥价` 小节点，一次覆盖约一个月

能力边界（实测）：
- ✅ 航班列表 ~36 条/天（比飞猪 10 条抽样全得多），含机型、航站楼、折扣舱
- ✅ 全月低价日历（一举解决 2a 覆盖稀疏）
- ⚠️ 价格是**裸价「¥X 起」**（最低舱位），和飞猪券后裸价同口径 → 都要补机建燃油
- ⚠️ 中转行是多段文本，本版不解析（多段税费要按段取距离，别硬算）
"""

from __future__ import annotations

import os
import re
import sys
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import browser as br, config, normalize as nz, taxes      # noqa: E402
from providers.base import (                                        # noqa: E402
    EMPTY, ERROR, OK, PARSE_ERROR, Offer, Provider, ProviderResult, Query, run_standalone,
)

ROW_RE = re.compile(
    r"^(?P<carrier>.*?)(?P<code>[A-Z]{2}\d{3,4})\s+(?P<aircraft>\S+?)\s+"
    r"(?P<dep>\d{2}:\d{2})\s+(?P<dep_ap>\S+?)\s+(?P<dur>\d+h\d+m)\s+"
    r"(?P<arr>\d{2}:\d{2})\s+(?P<arr_ap>\S+?)\s+¥\s?(?P<price>[\d,]+)\s*起?\s*(?P<rest>.*)$")

ROWS_JS = r"""
() => Array.from(document.querySelectorAll('.flight-item'))
        .map(el => (el.innerText || '').replace(/\s+/g, ' ').trim())
        .filter(t => t.length > 20)
"""

CAL_JS = r"""
() => {
  const out = [];
  for (const el of document.querySelectorAll('div,span,li,a')) {
    const t = (el.innerText || '').trim();
    if (!t || t.length > 20) continue;
    const m = t.match(/^(\d{2})-(\d{2})\s*周[一二三四五六日]\s*¥\s?(\d+)$/);
    if (m) out.push([m[1] + '-' + m[2], +m[3]]);
  }
  return out;
}
"""


def _load_rows(s, rounds: int = 6, step: int = 1400) -> list:
    """同程列表懒加载：滚到底把行补齐（只渲染可视区的行会漏航班）。"""
    rows, last = [], 0
    for _ in range(max(1, rounds)):
        cur = s.js(ROWS_JS) or []
        if len(cur) <= last and last:
            rows = cur
            break
        rows, last = cur, len(cur)
        try:
            s.page.mouse.wheel(0, step)
        except Exception:
            break
        s.wait(1100)
    return s.js(ROWS_JS) or rows


def _ap(name: str) -> str:
    """'白云机场T3' → '白云T3'。"""
    return (name or "").replace("机场", "")


def _year_of(mm_dd: str, base_date: str) -> str:
    """日历只给 MM-DD：跨年时补年（覆盖前后一个季度足够）。"""
    mm = int(mm_dd[:2])
    by, bm = int(base_date[:4]), int(base_date[5:7])
    year = by + 1 if mm < bm - 6 else by
    return "%04d-%s" % (year, mm_dd)


def _parse_row(raw: str) -> dict | None:
    """把一行 innerText 拆成字段。返回 None = 格式不认识。"""
    # 航司代码可能是 3U / 9C / 8L 这类「数字+字母」，别只认两个字母
    m_code = re.search(r"(?<![A-Z0-9])((?:[A-Z]{2}|[0-9][A-Z]|[A-Z][0-9])\d{3,4})(?![0-9])", raw)
    times = list(re.finditer(r"\b(\d{2}:\d{2})\b", raw))
    m_dur = re.search(r"(\d+)h(\d+)m", raw)
    m_price = re.search(r"¥\s?([\d,]+)", raw)
    if not (m_code and len(times) >= 2 and m_dur and m_price):
        return None

    def after(pos: int) -> str:
        tail = raw[pos:].strip()
        return tail.split()[0] if tail else ""

    carrier = raw[:m_code.start()].strip()
    aircraft = after(m_code.end())
    tail_after_arr = raw[times[1].end():]
    price_end = tail_after_arr.find("¥")
    meal = ""
    if price_end > 0:
        seg = tail_after_arr[:price_end]
        meal = (re.search(r"(有[早午晚餐]|干点餐|点心餐|点心|小食|餐食)", seg) or [None, ""])[1]
    rest = raw[m_price.end():]
    cabin = (re.search(r"(经济舱|公务舱|头等舱|明珠经济舱|超值经济舱|特惠经济舱)",
                       re.sub(r"[\d.]+折", "", rest)) or [None, "经济舱"])[1]
    return {
        "code": m_code.group(1), "carrier": carrier, "aircraft": aircraft,
        "dep": times[0].group(1), "arr": times[1].group(1),
        "dep_ap": after(times[0].end()), "arr_ap": after(times[1].end()),
        "duration_min": int(m_dur.group(1)) * 60 + int(m_dur.group(2)),
        "price": m_price.group(1).replace(",", ""),
        "discount": (re.search(r"([\d.]+折)", rest) or [None, ""])[1],
        "cabin": cabin or "经济舱", "meal": meal,
        "transfer": ("中转" in raw) or len(times) > 2,
    }


EXPAND_ALL_JS = """(codes) => {
  const items = [...document.querySelectorAll('.flight-item')];
  let n = 0;
  for (const code of codes) {
    const el = items.find(e => (e.innerText || '').includes(code));
    if (!el) continue;
    const btn = el.querySelector('.btn-select');
    if (!btn) continue;
    if ((btn.textContent || '').includes('收起')) { n++; continue; }
    btn.click();
    n++;
  }
  return n;
}"""

EXPAND_JS = """(code) => {
  const items = [...document.querySelectorAll('.flight-item')];
  const el = items.find(e => (e.innerText || '').includes(code));
  if (!el) return 'not-found';
  // 按钮是 span.btn-select（里面有 display:none 的「立减0」，按文本匹配会失手）
  const btn = el.querySelector('.btn-select');
  if (!btn) return 'no-button';
  if ((btn.textContent || '').includes('收起')) return 'already-open';
  btn.click();
  return 'clicked';
}"""

ITEM_TEXT_JS = """(code) => {
  const items = [...document.querySelectorAll('.flight-item')];
  const el = items.find(e => (e.innerText || '').includes(code));
  return el ? (el.innerText || '') : '';
}"""


def _parse_suppliers(text: str) -> list[dict]:
    """把展开后的运价块拆成 [{price, cabin, discount, refund}]。

    一段典型的供应商块（以「预订」结尾）：
      退改¥56起 提供行程单 免费托运行李额20KG 有午餐 ¥560 3折超值折扣 预订
    （行李额那一段本版不取：用户 2026-12-10 决定暂不比较）
    —— 价格取**块内最后一个 ¥数字**（前面的 ¥ 可能是「退改¥56起」）。
    """
    out = []
    for chunk in text.split("预订"):
        prices = re.findall(r"¥\s?([\d,]+)", chunk)
        if not prices:
            continue
        out.append({
            "price": prices[-1].replace(",", ""),
            "cabin": (re.search(r"(全价经济舱|超值经济舱|明珠经济舱|经济舱|公务舱|头等舱)",
                                chunk) or [None, "经济舱"])[1],
            "discount": (re.search(r"([\d.]+折)", chunk) or [None, ""])[1],
            "refund": (re.search(r"退改¥\s?(\d+)起", chunk) or [None, ""])[1],
        })
    return out


def _expand_top(s, rows: list, c: dict, warnings: list) -> dict:
    """一次批量点开所有航班的运价，取「全供应商最低价」+ 行李额/退改。

    两个坑决定了写法：
    1. 只展开「最便宜的前 N 个」是循环论证——列表价本身偏高时（实测 HU7151 报 ¥760，
       实际供应商最低 ¥560）它排不进前 N，就永远拿不到真实最低价。
    2. 逐个点开再等待，36 个航班要 90 秒以上。改成**一次点完、等一次、读全部**，
       固定开销约 4 秒，与航班数无关。
    """
    limit = int(c.get("expand_top", 40))
    if limit <= 0:
        return {}
    parsed = []
    for raw in rows:
        pr = _parse_row(raw)
        if pr and not pr["transfer"] and nz.money(pr["price"]) is not None:
            parsed.append(pr)
    codes, seen = [], set()
    for pr in parsed:                        # 去重后按列表顺序，最多 limit 个
        if pr["code"] and pr["code"] not in seen:
            seen.add(pr["code"])
            codes.append(pr["code"])
    codes = codes[:limit]
    if not codes:
        return {}

    try:
        clicked = s.page.evaluate(EXPAND_ALL_JS, codes)
    except Exception as e:
        warnings.append("同程批量展开失败（%s），本轮用列表「起」价" % type(e).__name__)
        return {}
    s.wait(int(c.get("expand_wait_ms") or 3800))

    out, empty = {}, 0
    for code in codes:
        try:
            text = s.page.evaluate(ITEM_TEXT_JS, code) or ""
        except Exception:
            continue
        sups = _parse_suppliers(text)
        if sups:
            out[code] = sups
        else:
            empty += 1
    if empty:
        warnings.append("同程 %d 个航班展开后没读到运价，沿用列表「起」价" % empty)
    if isinstance(clicked, int) and clicked < len(codes):
        warnings.append("同程展开 %d/%d 个航班（按钮未全部命中）" % (clicked, len(codes)))
    return out


class TongchengProvider(Provider):
    name = "tongcheng"
    label = "同程"
    kind = "flight"
    requires_login = False
    enabled = True

    def _conf(self) -> dict:
        c = config.provider_conf(self.name)
        return c or config.provider_conf("tongcheng_calendar")

    def url_of(self, q: Query) -> str:
        return ("https://www.ly.com/flights/itinerary/oneway/%s-%s"
                "?date=%s&from=%s&to=%s&fromairport=&toairport=&p=&childticket=0,0"
                % (nz.city_iata(q.from_city), nz.city_iata(q.to_city), q.dep_date,
                   quote(q.from_city), quote(q.to_city)))

    # ---------- 解析：按 token 取，别用一个巨型正则（餐食/折扣等可选段太多） ----------
    _samples = 1

    def _flight_offers(self, rows: list, q: Query, warnings: list,
                       expanded: dict | None = None) -> list[Offer]:
        """逐行解析后**按航班聚合取最低价**，不是「取第一行」。

        为什么必须聚合：同一航班可能出多行（不同舱位 / 不同供应商 / 中转与直达混排），
        取第一行会把「公务舱 ¥980」或「后渲染的那版价格」当成起价——
        2026-12-10 实测同程同一航班跨请求报过 ¥560 / ¥650 / ¥760 三个价，
        取第一行就会让比价矩阵随机跳动。聚合后取最低，才是「起价」的字面含义。
        """
        tax = taxes.estimate(q.from_city, q.to_city, 1)
        buckets: dict[tuple, list] = {}
        skipped = failed = 0
        for raw in rows:
            parsed = _parse_row(raw)
            if parsed is None:
                failed += 1
                continue
            if parsed["transfer"]:
                skipped += 1
                continue
            if nz.money(parsed["price"]) is None:
                failed += 1
                continue
            key = (parsed["code"] or nz.carrier_norm(parsed["carrier"]),
                   parsed["dep"], parsed["arr"])
            buckets.setdefault(key, []).append(parsed)

        out = []
        expanded = expanded or {}
        for key, group in buckets.items():
            group.sort(key=lambda r: nz.money(r["price"]) or 1e18)
            best = group[0]
            bare = nz.money(best["price"])
            levels = [{"price": nz.money(r["price"]), "cabin": r["cabin"],
                       "discount": r["discount"]} for r in group]
            seat, refund, basis = best["cabin"], "", None
            sups = expanded.get(best["code"]) or []
            if sups:
                eco = [x for x in sups if "经济舱" in x["cabin"]]
                pick = min(eco or sups, key=lambda x: nz.money(x["price"]) or 1e18)
                pv = nz.money(pick["price"])
                if pv is not None:
                    bare = min(bare, pv) if bare is not None else pv
                    seat = pick["cabin"] or seat
                    refund = ("退改¥%s起" % pick["refund"]) if pick["refund"] else ""
                    basis = "同程展开 %d 个供应商取最低" % len(sups)
                    levels = [{"price": nz.money(x["price"]), "cabin": x["cabin"],
                               "discount": x["discount"], "refund": x["refund"]}
                              for x in sups]
            if not best["code"]:
                seat, refund = best["cabin"], ""
            out.append(Offer(
                provider=self.name, kind="flight", date=q.dep_date,
                code=best["code"] or "", carrier=nz.carrier_norm(best["carrier"]),
                dep_city=q.from_city, arr_city=q.to_city,
                dep_time=best["dep"], arr_time=best["arr"],
                dep_point=_ap(best["dep_ap"]), arr_point=_ap(best["arr_ap"]),
                duration_min=best["duration_min"],
                price=round(bare + tax["total"], 2) if bare is not None else None,
                price_note="含机建+燃油(估)",
                seat_class=seat,
                refund=refund,
                deep_link=self.url_of(q),
                raw_price=best["price"],
                extra={"aircraft": best["aircraft"], "discount": best["discount"],
                       "meal": best["meal"],
                       "bare_price": bare, "tax": tax["total"], "tax_detail": tax,
                       "price_levels": levels if len({l["price"] for l in levels}) > 1 else [],
                       "fields_missing": ["refund", "seats"],   # 行李额本版不比较（用户决定）
                       "price_basis": basis or (
                           ("同程最低舱位「起」价（%d 次读数取最低）" % len(group))
                           if len({r["price"] for r in group}) > 1 else "同程最低舱位「起」价")},
            ))
        if getattr(self, "_samples", 1) > 1:
            warnings.append("同程取 %d 轮采样的最低价（起价跨请求会变，单轮读数不可靠）"
                            % getattr(self, "_samples", 1))
        if skipped:
            warnings.append("同程 %d 条中转行未解析（多段税费需按段取距离，先不算）" % skipped)
        if failed:
            warnings.append("同程 %d 行格式不认识（可能改版，见 raw 快照）" % failed)
        diffs = [(k, g) for k, g in buckets.items()
                 if len({r["price"] for r in g}) > 1]
        if diffs:
            sample = "；".join("%s %s" % (k[0] or "?", "/".join(r["price"] for r in g[:3]))
                              for k, g in diffs[:4])
            warnings.append("同程 %d 个航班多轮/多产品价格不一致，已取最低（%s%s）"
                            % (len(diffs), sample, " 等" if len(diffs) > 4 else ""))
        return nz.dedupe(out)

    def _calendar_offers(self, pairs: list, q: Query) -> list[Offer]:
        tax = taxes.estimate(q.from_city, q.to_city, 1)
        out, seen = [], set()
        for mm_dd, price in pairs or []:
            day = _year_of(mm_dd, q.dep_date)
            if day in seen:
                continue
            seen.add(day)
            out.append(Offer(
                provider=self.name, kind="calendar", date=day,
                price=round(price + tax["total"], 2), price_note="含机建+燃油(估)",
                seat_class="经济舱",
                extra={"bare_price": price, "tax": tax["total"],
                       "source": "tongcheng-calendar", "sampled_rows": 1,
                       "fields_missing": ["code", "times"],
                       "note": "日历最低价，无航班明细，不编造时刻"},
            ))
        return out

    # ---------- 主入口：一次页面加载，判闸 + 解析 + 留证 ----------
    def fetch(self, q: Query) -> ProviderResult:
        cfg = config.load()
        c = self._conf()
        settle = int(c.get("settle_ms", 6000))
        headless = c.get("headless")
        url = self.url_of(q)
        warnings: list[str] = []
        expanded: dict = {}
        tag = "%s-%s-%s" % (nz.city_iata(q.from_city), nz.city_iata(q.to_city), q.dep_date)

        try:
            with br.BrowserSession(self.name, cfg, headless=headless) as s:
                s.route_tag = tag
                rounds = int(c.get("scroll_rounds", 6))
                samples = max(1, min(3, int(c.get("samples", 2))))
                self._samples = samples
                code = s.goto(url)
                s.wait(settle)
                txt = s.text()
                status, detail = s.classify(code, txt)
                rows = _load_rows(s, rounds=rounds)
                # 同程「起」价跨请求会变（实测同一航班 560/650/760 都出现过）：
                # 再加载一两轮，合并后由 _flight_offers 取最低 —— 单轮读数等于赌运气
                for i in range(samples - 1):
                    s.goto(url)
                    s.wait(settle)
                    more = _load_rows(s, rounds=rounds)
                    if len(more) <= len(rows) and i > 0:
                        break
                    rows = rows + more
                # 对最便宜的 N 个航班展开运价：拿「全供应商最低价」+ 行李额/退改
                expanded = _expand_top(s, rows, c, warnings)
                cal = s.js(CAL_JS) or []
                self._refs = s.artifacts(tag)
                self._env = s.env()
                final_url = s.url()
        except Exception as e:                       # 浏览器层异常也要转 status（§3.2 规则 3）
            return ProviderResult(provider=self.name, label=self.label, kind=self.kind,
                                  status=ERROR, error="%s: %s" % (type(e).__name__, str(e)[:200]),
                                  status_detail="浏览器会话启动/导航失败",
                                  invocation={"type": "browser", "url": url})

        inv = {"type": "browser", "url": url, "final_url": final_url}

        if status in ("login_required", "blocked"):
            return ProviderResult(provider=self.name, label=self.label, kind=self.kind,
                                  status=status, status_detail=detail,
                                  warnings=["同程：%s（仅停本平台，其他照常）" % detail],
                                  invocation=inv)
        if not rows:
            # 页面在但没有航班行 —— 改版迹象，留证并明说，不装 empty
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind, status=PARSE_ERROR,
                status_detail="页面可访问但找不到 .flight-item 行（疑似改版）",
                error="rows=0, text_len=%d" % len(txt), warnings=warnings,
                invocation=inv)

        offers = self._flight_offers(rows, q, warnings, expanded)
        offers += self._calendar_offers(cal, q)
        offers = nz.dedupe(self.stamp(offers))
        n_fly = len([o for o in offers if o.kind == "flight"])
        if n_fly:
            warnings.append("同程 %d 个航班（页面快照，非实时库存）；价格为最低舱位「起」价" % n_fly)
        return ProviderResult(
            provider=self.name, label=self.label, kind=self.kind,
            status=OK if offers else EMPTY,
            status_detail="" if offers else "页面有行但解析不出可用报价",
            offers=offers, warnings=warnings, invocation=inv)

    def sample_extra(self) -> dict:
        ex = dict(getattr(self, "_refs", {}) or {})
        ex["env"] = getattr(self, "_env", {}) or {"engine": None, "headless": None,
                                                  "logged_in": None}
        return ex


if __name__ == "__main__":
    sys.exit(run_standalone(TongchengProvider()))
