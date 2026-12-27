#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""浏览器采样层（P2 平台共用）—— SPEC §3.3 / §8 / §9.2。

为什么要有它：去哪儿/携程/美团这类没有免签 JSON 接口的平台，只能靠真实浏览器会话采样。
这一层只做四件事，其余留给各 provider 自己的文件：

1. **会话**：persistent context（登录一次，cookie 留在 profile 里，headless 也能复用）
2. **取页**：goto / wait / inner_text / html / js（DOM 求值）
3. **留证**：raw HTML + 截图落到 `tools/.ticket_samples/raw/`，路径回填采样记录
4. **判闸**：登录墙 / 风控 / 重定向 的关键词与状态判定，统一转成 status（不外溢异常）

一个平台一个 profile 目录，避免并发互相踩 —— 这是解耦在浏览器层的延伸。
"""

from __future__ import annotations

import os
import re
import time
import uuid
from urllib.parse import urlparse
from datetime import datetime

from core import browser_policy as bpolicy, config, sampler

DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
             "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")

# 登录墙 / 风控特征（顺序敏感：先判登录，再判风控）
GATE_PATTERNS = [
    ("login_required", ["登录查看价格", "请先登录", "请登录", "扫码登录", "账号登录",
                        "手机号登录", "登录后查看", "立即登录"]),
    ("blocked", ["安全验证", "人机验证", "滑动验证", "验证码", "访问受限", "请求异常",
                 "whaleguard", "blockId", "拒绝访问", "系统繁忙", "访问过于频繁"]),
]


class BrowserSession:
    """with 语句管理一次采样会话。异常一律不外抛，由 safe() 兜底。"""

    def __init__(self, provider: str, cfg: dict | None = None, *, headless: bool | None = None,
                 mobile: bool = False, timeout_ms: int = 40000):
        self.cfg = cfg or config.load()
        self.provider = provider
        # 来源策略先过一遍：非法配置在启动浏览器之前就报，别等 40 秒超时
        self.policy = bpolicy.resolve(self.cfg)
        self.backend = self.policy["backend"]
        self.engine = self.policy["engine"]
        bcfg = ((self.cfg.get("browser") or {}).get("providers") or {}).get(provider, {})
        self.headless = bool(bcfg.get("headless", True) if headless is None else headless)
        self.mobile = bool(bcfg.get("mobile", mobile))
        self.timeout_ms = int(bcfg.get("timeout_ms", timeout_ms))
        self.route_tag = ""
        self._pw = None
        self._ctx = None
        self._page = None
        self.ua = MOBILE_UA if self.mobile else (bcfg.get("ua") or DEFAULT_UA)
    # ---------- 生命周期 ----------
    def __enter__(self):
        from playwright.sync_api import sync_playwright
        profile = config.dir_path("samples_dir") / "browser_profile" / self.provider
        profile.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        launch = {"headless": self.headless, "locale": "zh-CN",
                  "timezone_id": "Asia/Shanghai",
                  "viewport": {"width": 430, "height": 932} if self.mobile
                  else {"width": 1440, "height": 900}}
        # 只走 Edge：channel=msedge 用系统装的那份，不是 Playwright 自带的 Chromium
        if self.policy.get("channel"):
            launch["channel"] = self.policy["channel"]
        # 走 Edge 时不覆写 UA —— 真浏览器报真 UA，才不像脚本；移动端才需要改
        if self.mobile or self.policy.get("force_ua"):
            launch["user_agent"] = self.ua
        if self.mobile:
            launch.update({"is_mobile": True, "has_touch": True,
                           "device_scale_factor": 2})
        else:
            launch["device_scale_factor"] = 1
        try:
            self._ctx = self._pw.chromium.launch_persistent_context(str(profile), **launch)
        except Exception as e:
            self._pw.stop()
            msg = "%s: %s" % (type(e).__name__, str(e)[:200])
            if self.policy.get("channel") and ("not found" in msg.lower()
                                               or "distribution" in msg.lower()):
                raise bpolicy.BrowserPolicyError(
                    "Edge 启动失败：系统里没找到可用的 Edge（channel=%s）"
                    % self.policy["channel"],
                    hint="装 Edge，或把 config.json > browser.channel 指到已安装的 Edge") from e
            raise
        self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        self._page.set_default_timeout(self.timeout_ms)
        return self

    def __exit__(self, *exc):
        try:
            if self._ctx:
                self._ctx.close()
        except Exception:
            pass
        try:
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        return False

    # ---------- 导航与读取 ----------
    @property
    def page(self):
        return self._page

    def goto(self, url: str, wait_until: str = "domcontentloaded") -> int:
        resp = self._page.goto(url, wait_until=wait_until, timeout=self.timeout_ms)
        return getattr(resp, "status", 0) or 0

    def wait(self, ms: int = 3000) -> None:
        self._page.wait_for_timeout(ms)

    def text(self, limit: int = 20000) -> str:
        try:
            return self._page.inner_text("body")[:limit]
        except Exception:
            return ""

    def url(self) -> str:
        try:
            return self._page.url
        except Exception:
            return ""

    def title(self) -> str:
        try:
            return self._page.title()
        except Exception:
            return ""

    def js(self, expr: str):
        """在页面里求值；expr 必须是 `() => ...` 形式的函数字符串。"""
        try:
            return self._page.evaluate(expr)
        except Exception:
            return None

    def html(self) -> str:
        try:
            return self._page.content()
        except Exception:
            return ""

    # ---------- 留证（§9.2 raw_ref / screenshot_ref） ----------
    def artifacts(self, tag: str = "") -> dict:
        day = datetime.now().strftime("%Y-%m-%d")
        stamp = datetime.now().strftime("%H%M%S")
        base = "%s__%s__%s" % (self.provider, (tag or self.route_tag or "page")[:40], stamp)
        base = re.sub(r"[^\w\u4e00-\u9fa5.-]+", "-", base)
        refs = {"raw_ref": "", "screenshot_ref": ""}
        try:
            html = self.html()
            if html:
                refs["raw_ref"] = sampler.save_raw(base + ".html", html, day)
        except Exception:
            pass
        try:
            png = self._page.screenshot(full_page=False)
            refs["screenshot_ref"] = sampler.save_raw(base + ".png", png, day)
        except Exception:
            pass
        return refs

    # ---------- 判闸 ----------
    def classify(self, status_code: int = 0, text: str | None = None,
                 requested_url: str = "") -> tuple[str, str]:
        """返回 (status, detail)。ok/empty 由调用方按有没有报价决定。"""
        t = text if text is not None else self.text()
        cur = self.url()
        if status_code >= 400:
            if status_code in (401, 403):
                return "blocked", "HTTP %d（疑似风控拒绝）" % status_code
            if status_code == 432:
                return "blocked", "HTTP 432 whaleguard（携程风控墙）"
            return "error", "HTTP %d" % status_code
        for status, kws in GATE_PATTERNS:
            for kw in kws:
                if kw in t:
                    return status, "命中%s特征：「%s」" % (
                        "登录墙" if status == "login_required" else "风控/验证", kw)
        # 入口失效判定：请求的是深层页，落地却是首页/别的域名 → 说明入口被收掉了
        if requested_url:
            rp, fp = urlparse(requested_url), urlparse(cur)
            deep = len(rp.path.strip("/")) > 0
            landed_home = fp.path in ("", "/") or fp.netloc != rp.netloc
            if deep and landed_home:
                return "blocked", "入口失效：%s 被重定向到 %s" % (rp.path[:40] or "/", cur[:110])
        if len(t.strip()) < 80 and not any(k in cur for k in ("flight", "itinerary")):
            return "blocked", "页面被重定向到首页（入口失效）：%s" % cur[:120]
        return "ok", ""

    def env(self) -> dict:
        """采样记录里的 env：引擎来源写清楚，事后能审计「这次用的是不是 Edge」。"""
        return {"engine": self.engine, "backend": self.backend,
                "headless": self.headless, "logged_in": self.logged_in_hint()}

    def logged_in_hint(self) -> bool | None:
        """页面上若出现「登录」按钮 → 未登录；出现「退出/我的订单」→ 已登录；判断不了返回 None。"""
        t = self.text(4000)
        if any(k in t for k in ("退出登录", "我的订单", "我的机票")):
            return True
        if any(k in t for k in ("登录", "注册")):
            return False
        return None


def probe(provider: str, urls: list, cfg: dict | None = None, *, headless: bool | None = None,
          mobile: bool = False, settle_ms: int = 5000, route_tag: str = "") -> dict:
    """通用采样：按顺序试入口 URL，返回首个「有实质内容」的页面结果。

    返回值
      {status, status_detail, text, url, http, refs{raw_ref,screenshot_ref}, env{headless,logged_in}, tried[]}
    """
    cfg = cfg or config.load()
    tried, last = [], None
    with BrowserSession(provider, cfg, headless=headless, mobile=mobile) as s:
        s.route_tag = route_tag
        for u in urls:
            t0 = time.time()
            try:
                code = s.goto(u, "domcontentloaded")
                s.wait(settle_ms)
                txt = s.text()
                status, detail = s.classify(code, txt, requested_url=u)
                tried.append({"url": u, "http": code, "final_url": s.url(),
                              "status": status, "len": len(txt),
                              "elapsed_ms": int((time.time() - t0) * 1000)})
                last = {"status": status, "status_detail": detail, "text": txt,
                        "url": s.url(), "http": code,
                        "env": s.env(),
                        "title": s.title()}
                if status == "ok" and len(txt.strip()) >= 200:
                    last["refs"] = s.artifacts(route_tag)
                    last["tried"] = tried
                    return last
            except Exception as e:                 # 单个入口失败不影响下一个
                tried.append({"url": u, "http": 0, "status": "error",
                              "error": "%s: %s" % (type(e).__name__, str(e)[:120]),
                              "elapsed_ms": int((time.time() - t0) * 1000)})
                last = {"status": "error", "status_detail": "%s: %s" % (type(e).__name__, str(e)[:160]),
                        "text": "", "url": u, "http": 0,
                        "env": {"engine": s.engine, "backend": s.backend,
                                "headless": s.headless, "logged_in": None}, "title": ""}
        # 全部入口都不行：留最后一次的现场，便于下次改
        if last is not None:
            try:
                last["refs"] = s.artifacts(route_tag)
            except Exception:
                last.setdefault("refs", {"raw_ref": "", "screenshot_ref": ""})
            last["tried"] = tried
        return last or {"status": "error", "status_detail": "没有可用入口", "text": "",
                        "url": "", "http": 0, "refs": {}, "tried": tried,
                        "env": {"engine": None, "headless": None, "logged_in": None}}
