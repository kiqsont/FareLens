#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯格式化小工具：控制台 markdown 表格、金额、时长。"""

from __future__ import annotations


def money_str(v, dash: str = "—") -> str:
    if v is None:
        return dash
    return "¥%d" % round(v)


def hm(minutes: int) -> str:
    m = int(minutes or 0)
    if m <= 0:
        return "—"
    return "%dh%02d" % (m // 60, m % 60) if m >= 60 else "%dmin" % m


def md_table(headers: list, rows: list) -> str:
    """等宽 markdown 表（控制台里能对齐；不做花哨截断）。"""
    cells = [[("" if c is None else str(c)) for c in r] for r in rows]
    widths = []
    for i, h in enumerate(headers):
        w = _dw(h)
        for r in cells:
            if i < len(r):
                w = max(w, _dw(r[i]))
        widths.append(w)

    def line(cols):
        return "| " + " | ".join(c + " " * (widths[i] - _dw(c)) for i, c in enumerate(cols)) + " |"

    out = [line(headers), "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    out += [line(r + [""] * (len(widths) - len(r))) for r in cells]
    return "\n".join(out)


def _dw(s: str) -> int:
    """显示宽度：中文算 2。"""
    return sum(2 if ord(ch) > 127 else 1 for ch in str(s))
