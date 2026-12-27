#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""美团机票 —— providers/meituan.py（官方酒旅 Token 接口）。

网页入口已下线（301/303），唯一活路是官方端点
https://mcp-open-cater.meituan.com/v1/api/voyage/openapi/query，需 MEITUAN_HT_TOKEN
（或 ~/.config/meituan-travel/config.json 的 key）。单次约 14s 回 6 条「精选」Markdown。
价格口径：默认 prices_are=bare_inferred（展示价按税前推定，到手价=展示价+机建燃油）；
改含税口径设 gross；evaluate_only=true 时只作参考列。详见 references/meituan.md。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import config, normalize as nz, sampler, taxes         # noqa: E402
from providers.base import (                                        # noqa: E402
    BLOCKED, ERROR, LOGIN_REQUIRED, OK, PARSE_ERROR, TIMEOUT,
    Offer, ProviderResult, Query, run_standalone,
)
from providers.browser_provider import BrowserProbeProvider         # noqa: E402

MODE_HTTP = "ht_ai"
MODE_CLI = "ht_ai_cli"
MODE_BROWSER = "browser"

ENDPOINT = "https://mcp-open-cater.meituan.com/v1/api/voyage/openapi/query"
TOKEN_ENV = "MEITUAN_HT_TOKEN"
TOKEN_FILE = Path.home() / ".config" / "meituan-travel" / "config.json"
TOKEN_DOC = "https://developer.meituan.com/zh/v2/dev/token"
CHANNEL = "meituan-developer"

CABIN_LABEL = {"economy": "经济舱"}          # 只采经济舱（公务/头等已移除）

# 航司代码：3U / 9C / MU / HU…（同程那边的教训：别用死板的两字母）
CODE_RE = re.compile(r"^(?:[A-Z]{2}|[0-9][A-Z]|[A-Z][0-9])\d{3,4}$")
TIME_RE = re.compile(r"^\d{1,2}:\d{2}$")
PRICE_RE = re.compile(r"[¥￥]\s*(\d{1,6})(?:\.\d+)?")
# 脱敏价：¥5XX / ￥XX0 / ¥*** —— 有 ¥ 但没完整数字
MASKED_RE = re.compile(r"[¥￥]\s*[*xX×]|[¥￥]\s*\d*[xX×*]{2,}")


# ---------- Token / 请求 ----------
def _token() -> str:
    tok = (os.environ.get(TOKEN_ENV) or "").strip()
    if tok:
        return tok
    try:
        if TOKEN_FILE.exists():
            data = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return str(data.get("key") or "").strip()
    except Exception:
        pass
    return ""


def _query_text(q: Query) -> str:
    cabin = CABIN_LABEL.get(q.cabin, "经济舱")
    return ("%s到%s %s 的机票，%d 位成人，%s；"
            "请列出航班号、航司、起飞和到达时刻、机场航站楼、价格。"
            % (q.from_city, q.to_city, q.dep_date, q.adults, cabin))


def _post(token: str, q: Query, timeout: int) -> tuple[int, str, str]:
    """直连官方端点。返回 (HTTP 状态, 响应正文, 网络错误)。0 = 网络层失败。"""
    body = json.dumps({"city": q.from_city, "query": _query_text(q),
                       "originQuery": _query_text(q), "channel": CHANNEL},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(ENDPOINT, data=body, method="POST", headers={
        "Authorization": token,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "FareLens/1.0 (+%s)" % TOKEN_ENV,
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return int(getattr(r, "status", 200)), r.read().decode("utf-8", "ignore"), ""
    except urllib.error.HTTPError as e:
        return int(e.code), e.read().decode("utf-8", "ignore"), ""
    except Exception as e:                                    # noqa: BLE001
        return 0, "", "%s: %s" % (type(e).__name__, str(e)[:200])


# ---------- 解析 ----------
def _load_json(out: str):
    """stdout / 正文里可能先有一行进度，再接 JSON：逐字符找第一个能解析的对象。"""
    s = (out or "").strip()
    if not s:
        return None
    for i, ch in enumerate(s):
        if ch in "{[":
            try:
                return json.loads(s[i:])
            except Exception:
                continue
    return None


def _extract_text(obj) -> str:
    """从 JSON 里挖出那段可读文本（字段名官方没写死，按常见几种试）。"""
    if isinstance(obj, str):
        return obj.strip()
    if isinstance(obj, dict):
        for k in ("data", "content", "text", "markdown", "result", "answer", "message"):
            if k in obj and not isinstance(obj[k], (dict, list)):
                t = str(obj[k] or "").strip()
                if t and t not in ("SUCCESS", "FAILURE"):
                    return t
        for k in ("data", "content", "text", "markdown", "result", "answer"):
            if k in obj:
                t = _extract_text(obj[k])
                if t:
                    return t
        return ""
    if isinstance(obj, list):
        parts = [_extract_text(x) for x in obj]
        return "\n".join(p for p in parts if p)
    return ""


MD_LINK_RE = re.compile(r"\[([^\]]{6,400})\]\((https?://[^)\s]+)\)")
CODE_FIND_RE = re.compile(r"(?<![A-Z0-9])((?:[A-Z]{2}|[0-9][A-Z]|[A-Z][0-9])\d{3,4})(?![0-9])")
HM_ARROW_RE = re.compile(r"(\d{1,2}:\d{2})\s*[→\-~]\s*(\d{1,2}:\d{2})")
DUR_RE = re.compile(r"(\d+)\s*h\s*(\d+)\s*m", re.I)
AIRPORT_SEG_RE = re.compile(
    r"([\u4e00-\u9fa5]{2,4})·([\u4e00-\u9fa5A-Za-z0-9]{1,8})\s*→\s*"
    r"([\u4e00-\u9fa5]{2,4})·([\u4e00-\u9fa5A-Za-z0-9]{1,8})")
CABIN_RE = re.compile(r"(超级经济舱|经济舱|公务舱|头等舱)")
DATE_IN_TEXT_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _row_from_md_link(text: str, url: str) -> dict | None:
    """官方实测格式（2026-12-11）：

    `[海航｜首都航空JD5161 广州·白云→成都·天府 2026-12-20 07:50→10:05 2h15m 经济舱 ¥328](http://dpurl.cn/xxx)`

    必须在链接文字里同时出现 航班号 / `HH:MM→HH:MM` / `¥数字`，少一样就返回 None。
    """
    pm = PRICE_RE.search(text)
    cm = CODE_FIND_RE.search(text)
    hm = HM_ARROW_RE.search(text)
    if not (pm and cm and hm):
        return None
    price = float(pm.group(1))
    if not (30 <= price <= 60000):
        return None
    seg = AIRPORT_SEG_RE.search(text)
    dur = DUR_RE.search(text)
    cabin = CABIN_RE.search(text)
    head = text[:cm.start()].strip(" ｜|，,、")
    carrier = nz.carrier_norm(head) if head and ("航" in head or "空" in head) else ""
    dm = DATE_IN_TEXT_RE.search(text)
    return {
        "code": cm.group(1),
        "carrier": carrier,
        "dep": nz.hm(hm.group(1)), "arr": nz.hm(hm.group(2)),
        "dep_point": seg.group(2) if seg else "",
        "arr_point": seg.group(4) if seg else "",
        "duration_min": (int(dur.group(1)) * 60 + int(dur.group(2))) if dur else 0,
        "cabin": cabin.group(1) if cabin else "",
        "price": price, "price_raw": pm.group(0),
        "deep": url,
        "date": dm.group(1) if dm else "",
    }


def _rows_from_text(text: str) -> tuple[list[dict], int, int]:
    """文本 → 原始行。返回 (rows, 丢弃行数, 脱敏行数)。

    三层：① 官方 Markdown 链接行（主力，已实测）② 表格行 ③ 自由文本兜底。
    机票必须是「航班号 + 两个时刻 + 完整 ¥数字」三者齐备，缺一个就丢。
    """
    rows, dropped, masked = [], 0, 0
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue

        # ① 官方链接行
        m = MD_LINK_RE.search(line)
        if m:
            row = _row_from_md_link(m.group(1), m.group(2))
            if row:
                rows.append(row)
            elif re.search(r"[¥￥]", m.group(1)):
                if MASKED_RE.search(m.group(1)):
                    masked += 1
                dropped += 1
            continue

        has_money = bool(re.search(r"[¥￥]", line))
        cells = [c.strip() for c in line.strip("|").split("|")] if "|" in line else []
        code = ""
        for c in cells:
            mm = re.match(r"^([A-Z0-9]{2}\d{3,4})", c.upper().replace(" ", ""))
            if mm and CODE_RE.match(mm.group(1)):
                code = mm.group(1)
                break
        times = [c for c in cells if TIME_RE.match(c)] if cells else []
        if not code:
            mm = CODE_FIND_RE.search(line)
            if mm and CODE_RE.match(mm.group(1)):
                code = mm.group(1)
                times = re.findall(r"\b(\d{1,2}:\d{2})\b", line)
        price_cell = ""
        for c in (cells or [line]):
            if PRICE_RE.search(c):
                price_cell = c
                break
        if not has_money:
            continue          # 标题、说明、寒暄：静默跳过
        if MASKED_RE.search(line):
            masked += 1
            dropped += 1
            continue
        if not code or len(times) < 2 or not price_cell:
            dropped += 1
            continue
        mm = PRICE_RE.search(price_cell)
        price = float(mm.group(1)) if mm else None
        if price is None or not (30 <= price <= 60000):
            dropped += 1
            continue
        carrier = ""
        for c in cells:
            if ("航空" in c or "航" in c) and len(c) <= 12 and "机场" not in c:
                carrier = c
                break
        airport_dep = airport_arr = ""
        for c in cells:
            if "机场" in c or re.search(r"T\d$", c):
                if not airport_dep:
                    airport_dep = c
                elif not airport_arr and c != airport_dep:
                    airport_arr = c
        rows.append({
            "code": code, "carrier": carrier,
            "dep": nz.hm(times[0]), "arr": nz.hm(times[1]),
            "dep_point": airport_dep, "arr_point": airport_arr,
            "price": price, "price_raw": price_cell,
            "cabin": "经济舱" if "经济" in line else ("公务舱" if "公务" in line else ""),
        })
    return rows, dropped, masked


class MeituanProvider(BrowserProbeProvider):
    """默认直连官方酒旅接口；`backend=browser` 保留旧入口留证。"""

    name = "meituan"
    label = "美团"
    kind = "flight"
    requires_login = True           # 官方接口要 Token；browser 要登录态
    enabled = False                 # 类默认关；config.json > providers.meituan.enabled 可开
    settle_ms = 6000

    # ---------- 旧留证路径 ----------
    def urls(self, q: Query) -> list[str]:
        return ["https://www.meituan.com/flight/", "https://i.meituan.com/flight/"]

    # ---------- 模式 ----------
    def _mode(self) -> str:
        m = str(config.provider_conf(self.name).get("backend") or MODE_HTTP).lower()
        return m if m in (MODE_HTTP, MODE_CLI, MODE_BROWSER) else MODE_HTTP

    def fetch(self, q: Query) -> ProviderResult:
        mode = self._mode()
        if mode == MODE_BROWSER:
            return super().fetch(q)
        if mode == MODE_CLI:
            return self._fetch_cli(q)
        return self._fetch_http(q)

    # ---------- 官方 HTTP ----------
    def _fetch_http(self, q: Query) -> ProviderResult:
        c = config.provider_conf(self.name)
        inv = {"type": "http", "endpoint": ENDPOINT, "channel": CHANNEL}
        timeout = int(c.get("timeout_s", 180))

        token = _token()
        if not token:
            return self._need_token(inv)

        status, body, net_err = _post(token, q, timeout)
        raw_ref = self._save_raw(body or net_err, q)
        if raw_ref:
            inv["raw_ref"] = raw_ref

        if status == 0:
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind,
                status=TIMEOUT if "timeout" in net_err.lower() else ERROR,
                status_detail="连不上官方接口：%s" % net_err[:100],
                warnings=["美团只停本平台，其他源照常"], invocation=inv)
        if status in (401, 403):
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind,
                status=LOGIN_REQUIRED,
                status_detail="HTTP %d：Token 无效或未申请（%s）"
                              % (status, self._reason(body)),
                warnings=["Token 只放环境变量 %s 或 CLI 自己的配置；本 skill 不存凭据" % TOKEN_ENV],
                invocation=inv)
        if status == 429:
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind, status=BLOCKED,
                status_detail="HTTP 429：官方接口限流（不是没票）", invocation=inv)
        if status >= 500:
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind, status=ERROR,
                status_detail="官方接口 %d：%s" % (status, self._reason(body)),
                invocation=inv)

        payload = _load_json(body)
        err = (payload.get("errorInfo") or {}) if isinstance(payload, dict) else {}
        if str(err.get("errorCode") or "") in ("401", "403"):
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind,
                status=LOGIN_REQUIRED,
                status_detail="鉴权失败：%s" % (err.get("reason") or err.get("errorMsg") or "401"),
                warnings=["换一个有效 Token 再试；这不是「无航班」"], invocation=inv)

        text = _extract_text(payload) if payload is not None else body
        if not text:
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind, status=PARSE_ERROR,
                status_detail="HTTP %d 但正文挖不出可读文本" % status,
                warnings=["原文见 %s" % raw_ref if raw_ref else ""], invocation=inv)

        rows, dropped, masked = _rows_from_text(text)
        more = ""
        for mm in MD_LINK_RE.finditer(text):
            if re.search(r"更多|其他|全部", mm.group(1)) and "dpurl" in mm.group(2):
                more = mm.group(2)
                break
        tax = taxes.estimate(q.from_city, q.to_city, q.adults)
        prices_are = str(c.get("prices_are") or "bare_inferred").lower()
        gross = prices_are == "gross"
        offers = []
        for r in rows:
            bare = float(r["price"])
            price = bare if gross else round(bare + tax["total"], 2)
            offers.append(Offer(
                provider=self.name, kind="flight", date=r.get("date") or q.dep_date,
                code=r["code"], carrier=nz.carrier_norm(r["carrier"]),
                dep_city=q.from_city, arr_city=q.to_city,
                dep_time=r["dep"], arr_time=r["arr"],
                dep_point=nz.short_point(r["dep_point"]),
                arr_point=nz.short_point(r["arr_point"]),
                duration_min=int(r.get("duration_min") or 0),
                price=price,
                price_note="平台已含税" if gross else "含机建+燃油(估)",
                seat_class=r["cabin"] or "经济舱",
                deep_link=r.get("deep") or "",
                raw_price=r["price_raw"],
                extra={"bare_price": bare, "tax": 0 if gross else tax["total"],
                       "tax_detail": tax, "price_verified": False,
                       "evaluate_only": bool(c.get("evaluate_only", False)),
                       "price_basis": ("官方展示价按已含税处理" if gross else
                                       "官方展示价为税前（同航班低于燃油+机建下限，推定裸价）"),
                       "raw_ref": raw_ref,
                       "fields_missing": [] if r.get("duration_min") else ["duration_min"]},
                warnings=["美团价格为推定裸价 + 税费估算，未与结算页对账"],
            ))
        warns = []
        if not gross:
            cheapest = int(min([r["price"] for r in rows]) if rows else 0)
            warns.append("美团展示价按裸价处理：最低 ¥%d，若已含税则裸价只剩 ¥%d，"
                         "比单段燃油还低，不可能；到手价 = 展示价 + ¥%d 估算"
                         % (cheapest, max(cheapest - tax["total"], 0), tax["total"]))
        if masked:
            warns.append("剔除 %d 条价格脱敏（¥XX 占位）的航班——美团要跳 App 才给实价" % masked)
        if dropped:
            warns.append("丢弃 %d 行不完整解析（机票须航班号+两个时刻+完整价格齐备）" % dropped)
        if more:
            warns.append("官方只回「精选」航班（本次 %d 条），其余在 %s" % (len(offers), more))
        else:
            warns.append("美团返回是对话式摘录，条数可能少于实际航班（抽样非全集）")

        if not offers:
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind, status=PARSE_ERROR,
                status_detail="官方返回了正文，但没解析出可核对的航班行（可能全为脱敏价）",
                warnings=[w for w in warns if w] + (
                    ["原文见 %s，照它补解析规则" % raw_ref] if raw_ref else []),
                invocation=inv)

        return ProviderResult(
            provider=self.name, label=self.label, kind=self.kind, status=OK,
            offers=nz.dedupe(self.stamp(offers)), warnings=warns, invocation=inv)

    @staticmethod
    def _reason(body: str) -> str:
        obj = _load_json(body) or {}
        if isinstance(obj, dict):
            info = obj.get("errorInfo") or {}
            return str(info.get("reason") or obj.get("msg") or "")[:120]
        return ""

    def _need_token(self, inv: dict) -> ProviderResult:
        return ProviderResult(
            provider=self.name, label=self.label, kind=self.kind,
            status=LOGIN_REQUIRED,
            status_detail="未配置 %s，本次未纳入美团（网页入口 301/303 已废，仅开放官方酒旅 Token）" % TOKEN_ENV,
            warnings=["美团未参与本次比价：未配置环境变量 %s。去 %s 申请 Token，设为环境变量后"
                      "**新开终端或重启 WorkBuddy** 再重跑（已启动的进程不会刷新环境变量）" % (TOKEN_ENV, TOKEN_DOC)],
            invocation=inv)

    # ---------- 官方 npm CLI（对照用，非默认） ----------
    def _fetch_cli(self, q: Query) -> ProviderResult:
        c = config.provider_conf(self.name)
        inv = {"type": "cli", "cmd": "npx -y @meituan-travel/ht-ai query"}
        if not _token():
            return self._need_token(inv)
        npx = shutil.which("npx") or shutil.which("npx.cmd")
        if not npx:
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind, status=ERROR,
                status_detail="本机没有 npx；用默认 backend=ht_ai 就不需要 Node",
                invocation=inv)
        tq = _query_text(q)
        cmd = [npx, "-y", str(c.get("package") or "@meituan-travel/ht-ai@latest"),
               "query", "--query", tq, "--origin-query", tq,
               "--city", q.from_city, "--channel", CHANNEL, "-o", "json"]
        if os.name == "nt":
            cmd = ["cmd", "/c"] + cmd
        inv["cmd"] = " ".join(cmd)
        try:
            p = subprocess.run(cmd, capture_output=True,
                               timeout=int(c.get("timeout_s", 180)))
        except subprocess.TimeoutExpired:
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind, status=TIMEOUT,
                status_detail="官方 CLI 超时（正常 1~2 分钟）", invocation=inv)
        out = (p.stdout or b"").decode("utf-8", "ignore").strip()
        err = (p.stderr or b"").decode("utf-8", "ignore").strip()
        payload = _load_json(out)
        text = _extract_text(payload) if payload is not None else out
        rows, dropped, masked = _rows_from_text(text)
        if not rows:
            return ProviderResult(
                provider=self.name, label=self.label, kind=self.kind, status=PARSE_ERROR,
                status_detail="CLI 退出码 %s，未解析出航班行（CLI 会把 401 说成 Bad Request）"
                              % p.returncode,
                error=(err or out)[:300], invocation=inv)
        tax = taxes.estimate(q.from_city, q.to_city, q.adults)
        gross = str(c.get("prices_are") or "bare_inferred").lower() == "gross"
        offers = [Offer(
            provider=self.name, kind="flight", date=r.get("date") or q.dep_date, code=r["code"],
            carrier=nz.carrier_norm(r["carrier"]), dep_city=q.from_city, arr_city=q.to_city,
            dep_time=r["dep"], arr_time=r["arr"],
            duration_min=int(r.get("duration_min") or 0),
            price=r["price"] if gross else round(float(r["price"]) + tax["total"], 2),
            price_note="平台已含税" if gross else "含机建+燃油(估)",
            seat_class=r["cabin"] or "经济舱",
            deep_link=r.get("deep") or "", raw_price=r["price_raw"],
            extra={"bare_price": float(r["price"]), "tax": 0 if gross else tax["total"],
                   "tax_detail": tax, "price_verified": False,
                   "evaluate_only": bool(c.get("evaluate_only", False)),
                   "price_basis": "官方 CLI 文本价；按裸价补机建燃油（推定）"},
        ) for r in rows]
        return ProviderResult(
            provider=self.name, label=self.label, kind=self.kind, status=OK,
            offers=nz.dedupe(self.stamp(offers)),
            warnings=["CLI 路径仅作对照：它会把 401 吞成 Bad Request，排查优先用默认路径"],
            invocation=inv)

    def _save_raw(self, text: str, q: Query) -> str:
        if not text:
            return ""
        try:
            day = datetime.now().strftime("%Y-%m-%d")
            name = "meituan__%s-%s__%s__%s.txt" % (
                nz.city_iata(q.from_city), nz.city_iata(q.to_city), q.dep_date,
                datetime.now().strftime("%H%M%S"))
            return sampler.save_raw(name, text, day)
        except Exception:
            return ""

    def sample_extra(self) -> dict:
        return dict(getattr(self, "_refs", {}) or {})


def _raw_probe(argv: list[str]) -> int:
    """`--raw`：不解析，只把官方原文打出来（拿到 Token 后第一步就靠它看格式）。"""
    import argparse
    ap = argparse.ArgumentParser(prog="python -m providers.meituan --raw")
    ap.add_argument("--from", dest="frm", default="广州")
    ap.add_argument("--to", required=True)
    ap.add_argument("--date", required=True)
    a = ap.parse_args(argv)
    q = Query(from_city=a.frm, to_city=a.to, dep_date=a.date)
    token = _token()
    if not token:
        print("没有 %s：先去 %s 领 Token" % (TOKEN_ENV, TOKEN_DOC))
        return 3
    status, body, err = _post(token, q, 180)
    print("HTTP %s  %s" % (status, err))
    print(body)
    return 0 if status == 200 else 1


if __name__ == "__main__":
    if "--raw" in sys.argv:
        sys.exit(_raw_probe([a for a in sys.argv[1:] if a != "--raw"]))
    sys.exit(run_standalone(MeituanProvider()))
