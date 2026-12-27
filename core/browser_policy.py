#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""浏览器来源策略 —— 只允许 Edge，禁止 WorkBuddy 内置浏览器与自带 Chromium。

配置层：config.json > browser.backend / allow_bundled_chromium；
脚本层：resolve() 非法配置直接抛 BrowserPolicyError，不静默回退；
会话层：select_agent_browser() 只认 type=extension 的 Edge，拒绝内置浏览器。
原因：内置/无头指纹会被风控拦（携程 432），且复用不到用户真实的登录态。
"""

from __future__ import annotations

BACKEND_EDGE = "edge"          # 系统安装的 Edge（channel="msedge"）
BACKEND_BUNDLED = "bundled"    # Playwright 自带 Chromium —— 默认禁止
ALLOWED_BACKENDS = (BACKEND_EDGE, BACKEND_BUNDLED)
DEFAULT_BACKEND = BACKEND_EDGE

# WorkBuddy 内置浏览器：browsers_list 里 type=desktop / name=WorkBuddy Browser
IAB_TYPES = ("desktop",)
IAB_NAMES = ("workbuddy browser", "workbuddy 内置浏览器")
EXTENSION_TYPE = "extension"
EDGE_HINTS = ("edge", "微软")

EDIT_HINT = ("在 WorkBuddy 设置 > 智能体 > 浏览器控制里给 Edge 装好扩展并启用；"
             "扩展装好后重启 Edge，browsers_list 里才会出现 type=extension 的 Edge")
CONFIG_HINT = ('要用内置 Chromium 需显式改 config.json > browser.allow_bundled_chromium = true'
               '（不建议：会被风控拦）')


class BrowserPolicyError(RuntimeError):
    """违反浏览器来源限制。带可执行的下一步，不要让它变成一句『失败了』。"""

    def __init__(self, message: str, *, hint: str = ""):
        super().__init__(message)
        self.hint = hint

    def __str__(self) -> str:  # noqa: D105
        base = super().__str__()
        return "%s%s" % (base, ("\n  怎么改：" + self.hint) if self.hint else "")


def _bcfg(cfg: dict | None = None) -> dict:
    from core import config  # 延迟导入，避免循环依赖
    return ((cfg or config.load()).get("browser") or {})


def resolve(cfg: dict | None = None) -> dict:
    """把配置解析成一次会话要用的参数。非法配置在这里就报，不带到 launch 里。"""
    b = _bcfg(cfg)
    backend = str(b.get("backend") or DEFAULT_BACKEND).strip().lower()
    if backend not in ALLOWED_BACKENDS:
        raise BrowserPolicyError(
            "browser.backend=%r 不认识（只接受 edge / bundled）" % backend,
            hint="config.json > browser.backend 改成 \"edge\"")
    allow_bundled = bool(b.get("allow_bundled_chromium", False))
    if backend == BACKEND_BUNDLED and not allow_bundled:
        raise BrowserPolicyError(
            "被策略拒绝：要求用 bundled Chromium，但 browser.allow_bundled_chromium=false。"
            "本项目只允许走 Edge（用户 2026-12-10 定的限制）。",
            hint=CONFIG_HINT)

    channel = b.get("channel") if backend == BACKEND_EDGE else None
    channel = channel or ("msedge" if backend == BACKEND_EDGE else None)
    return {
        "backend": backend,
        "channel": channel,
        "engine": "Edge" if backend == BACKEND_EDGE else "Chromium(bundled)",
        "allow_bundled": allow_bundled,
        # 走 Edge 时不强制 UA：让 Edge 报自己的真 UA，才叫「正常访客」
        "force_ua": bool(b.get("force_ua", False)),
        "note": str(b.get("note") or ""),
    }


def require_edge(cfg: dict | None = None) -> dict:
    """只允许 Edge 的强校验（写死在代码里的路线，不随配置漂移）。"""
    info = resolve(cfg)
    if info["backend"] != BACKEND_EDGE:
        raise BrowserPolicyError(
            "被策略拒绝：当前 backend=%s，但本路径只允许 Edge。" % info["backend"],
            hint=CONFIG_HINT)
    return info


# ---------- 会话层：agent 手动开浏览器时用 ----------
def _is_iab(instance: dict) -> bool:
    t = str(instance.get("type") or "").lower()
    n = str(instance.get("name") or "").strip().lower()
    return t in IAB_TYPES or n in IAB_NAMES


def _is_edge(instance: dict) -> bool:
    fam = str(instance.get("family") or "").lower()
    if fam:
        return fam == "edge"
    md = instance.get("metadata") or {}
    blob = ("%s %s %s" % (instance.get("name") or "", instance.get("type") or "",
                          md.get("family") or "")).lower()
    return any(h in blob for h in EDGE_HINTS)


def select_agent_browser(instances: list, prefer: str = "edge") -> dict:
    """从 browsers_list 结果里挑一个可用的扩展浏览器。

    只认 type=extension；type=desktop（内置浏览器）**永远排除**，
    哪怕它是唯一一个——宁可报错让用户去开 Edge，也不偷偷用内置的。
    """
    ext = [i for i in (instances or []) if str(i.get("type") or "").lower() == EXTENSION_TYPE
           and not _is_iab(i)]
    if not ext:
        only_iab = bool([i for i in (instances or []) if _is_iab(i)])
        raise BrowserPolicyError(
            "没有可用的扩展浏览器：只连上了 WorkBuddy 内置浏览器（已被策略禁止使用）"
            if only_iab else
            "没有可用的扩展浏览器：browsers_list 为空或全是内置浏览器",
            hint=EDIT_HINT)
    if prefer == "edge":
        edge = [i for i in ext if _is_edge(i)]
        if not edge:
            raise BrowserPolicyError(
                "连上了扩展浏览器，但不是 Edge（当前：%s）。本项目只允许 Edge，"
                "避免不同内核的指纹差异让采样结论不可比。"
                % "、".join(str(i.get("name")) for i in ext),
                hint=EDIT_HINT)
        return edge[0]
    return ext[0]


def describe(cfg: dict | None = None) -> str:
    """报告脚注用：一句话说明本次浏览器来源。"""
    try:
        info = resolve(cfg)
    except BrowserPolicyError as e:
        return "浏览器来源：策略校验未通过 —— %s" % str(e).splitlines()[0]
    if info["backend"] == BACKEND_EDGE:
        return "浏览器来源：Edge（系统安装，channel=msedge，无头可切换）；禁用内置浏览器"
    return "浏览器来源：bundled Chromium（已显式开白名单，会被风控拦，仅调试用）"


def _selftest() -> int:
    import json
    import sys
    fake = [
        {"browser_id": 1, "name": "WorkBuddy Browser", "type": "desktop"},
    ]
    print("① 只有内置浏览器 →", end=" ")
    try:
        select_agent_browser(fake)
        print("❌ 竟然放过了")
    except BrowserPolicyError as e:
        print("✅ 拒绝：", str(e).splitlines()[0])
    fake2 = fake + [{"browser_id": 2, "name": "Edge", "type": "extension"}]
    print("② 内置 + Edge →", end=" ")
    try:
        b = select_agent_browser(fake2)
        print("✅ 选中", b["name"])
    except BrowserPolicyError as e:
        print("❌ 误伤：", e)
    fake3 = [{"browser_id": 3, "name": "Chrome", "type": "extension"}]
    print("③ 只有 Chrome →", end=" ")
    try:
        select_agent_browser(fake3)
        print("❌ 不该放过")
    except BrowserPolicyError as e:
        print("✅ 拒绝：", str(e).splitlines()[0])
    print("④ 配置解析 →", json.dumps(resolve(), ensure_ascii=False))
    print("⑤", describe())
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_selftest())
