#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HTML 报告：四块顺序固定 + 价格曲线（SPEC §4 / §12 P3）。

设计取舍：
- 单文件自包含 —— CSS 构建时内联，曲线用内联 SVG，不引 CDN、不依赖网络，发出去就能看。
- 「不编造」优先 —— 没数据的块明确写「没拿到 + 原因」，不画空图、不填假时刻。
"""

from __future__ import annotations

import html
import os
from datetime import datetime

from core import browser_policy as bpolicy, capture, config, score, taxes
from core.fmt import hm, money_str

CABIN = {"economy": "经济舱"}               # 只采经济舱（公务/头等已移除）

CSS_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "assets", "report.css")


def esc(v) -> str:
    return html.escape("" if v is None else str(v))


def write(model: dict, cfg: dict | None = None) -> str:
    cfg = cfg or config.load()
    q = model["query"]
    out_dir = config.dir_path("reports_dir", cfg)
    stamp = datetime.now().strftime("%H%M")
    path = out_dir / ("%s-%s__%s__%s.html" % (q["from"], q["to"], model["dep_date"], stamp))
    path.write_text(render(model), encoding="utf-8")
    try:
        return str(path.relative_to(config.workspace_root(cfg)))
    except ValueError:
        return str(path)


# ---------- 组件 ----------
def table(headers: list, rows: list, cls: str = "", numeric: set | None = None,
          marks: set | None = None) -> str:
    numeric, marks = numeric or set(), marks or set()
    head = "".join("<th>%s</th>" % esc(h) for h in headers)
    body = []
    for r in rows:
        cells = []
        for i, c in enumerate(r):
            klass = []
            if i in numeric:
                klass.append("num")
            if r and r[0] in marks:
                pass
            cells.append('<td class="%s">%s</td>' % (" ".join(klass), c if _is_html(c) else esc(c)))
        tr_cls = ' class="target"' if r and r[0] in marks else ""
        body.append("<tr%s>%s</tr>" % (tr_cls, "".join(cells)))
    return ('<div class="tw"><table class="%s"><thead><tr>%s</tr></thead>'
            '<tbody>%s</tbody></table></div>') % (cls, head, "".join(body))


def _is_html(s) -> bool:
    return isinstance(s, str) and s.startswith("<")


def chart(points: list[dict], *, x_key: str = "date", y_key: str = "price",
          height: int = 170, label: str = "") -> str:
    """内联 SVG 折线图：价格越低越好，纵轴反向不翻转（越低越靠下=更直观？否）——
    这里纵轴「高价在上」，因为价格数字本身有意义，读者按数字读。"""
    pts = [(p[x_key], float(p[y_key])) for p in points if p.get(y_key)]
    if len(pts) < 2:
        return ""
    w, pad_l, pad_r, pad_t, pad_b = 960, 52, 16, 16, 34
    ys = [v for _, v in pts]
    lo, hi = min(ys), max(ys)
    if hi - lo < 1:
        hi, lo = hi + 10, max(0, lo - 10)
    span = hi - lo

    def X(i):
        return pad_l + (w - pad_l - pad_r) * (i / (len(pts) - 1))

    def Y(v):
        return pad_t + (height - pad_t - pad_b) * (1 - (v - lo) / span)

    grid = []
    for k in range(4):
        v = lo + span * k / 3
        y = Y(v)
        grid.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#eef0f4" stroke-width="1"/>'
                    % (pad_l, y, w - pad_r, y))
        grid.append('<text x="%d" y="%.1f" font-size="11" fill="#8b93a1" text-anchor="end">¥%d</text>'
                    % (pad_l - 8, y + 4, round(v)))
    poly = " ".join("%.1f,%.1f" % (X(i), Y(v)) for i, (_, v) in enumerate(pts))
    dots = "".join('<circle cx="%.1f" cy="%.1f" r="3" fill="#2563eb"/>' % (X(i), Y(v))
                   for i, (_, v) in enumerate(pts))
    low_i = min(range(len(pts)), key=lambda i: pts[i][1])
    dots += ('<circle cx="%.1f" cy="%.1f" r="6" fill="none" stroke="#047857" stroke-width="2"/>'
             % (X(low_i), Y(pts[low_i][1])))
    step = max(1, len(pts) // 10)

    def _lab(d):
        t = str(d)
        if len(t) == 10:
            return t[5:]
        if len(t) > 10:
            return t[5:16]
        return t

    labels = "".join(
        '<text x="%.1f" y="%d" font-size="11" fill="#8b93a1" text-anchor="%s">%s</text>'
        % (X(i), height - 12, "start" if i == 0 else ("end" if i == len(pts) - 1 else "middle"),
           esc(_lab(d)))
        for i, (d, _) in enumerate(pts) if i % step == 0 or i == len(pts) - 1)
    return ('<div class="chart"><svg viewBox="0 0 %d %d" role="img" aria-label="%s">%s'
            '<polyline points="%s" fill="none" stroke="#2563eb" stroke-width="2.2" '
            'stroke-linejoin="round"/>%s%s</svg></div>') % (
        w, height, esc(label), "".join(grid), poly, dots, labels)


def _status_pill(status: str) -> str:
    cls = {"ok": "ok", "empty": "off", "disabled": "off",
           "login_required": "warn", "blocked": "warn"}.get(status, "warn")
    return '<span class="pill %s">%s</span>' % (cls, esc(status))


def _delta_cell(v) -> str:
    if v is None:
        return '<span class="muted">—</span>'
    if v > 0:
        return '<span class="up">+¥%d</span>' % round(v)
    if v < 0:
        return '<span class="down">−¥%d</span>' % round(-v)
    return '<span class="muted">持平</span>'


# ---------- 主渲染 ----------
def render(model: dict) -> str:
    cfg = config.load()
    q = model["query"]
    r = model["routes"]
    b1, b2a, b2b, b3, b4 = (model["block1"], model["block2a"], model["block2b"],
                            model["block3"], model["block4"])

    hero = ['<header class="hero">',
            '<h1>%s → %s</h1>' % (esc(r["from"]), esc(r["to"])),
            '<div class="sub">出发日 %s（%s） · %d 成人 · %s · 生成于 %s</div>'
            % (esc(model["dep_date"]), esc(model["dep_weekday"]), q["adults"],
               esc(CABIN.get(q.get("cabin"), q.get("cabin"))), esc(model["generated_at"]))]
    if r.get("from_airports") or r.get("to_airports"):
        hero.append('<span class="chip">%s %s</span><span class="chip">%s %s</span>'
                    % (esc(r["from"]), esc(r["from_airports"] or "—"),
                       esc(r["to"]), esc(r["to_airports"] or "—")))
    if model["login_gate"]:
        hero.append('<span class="chip">需登录：%s</span>'
                    % esc("、".join(p["label"] for p in model["login_gate"])))
    if model.get("throttled"):
        hero.append('<span class="chip">被风控：%s</span>'
                    % esc("、".join(p["label"] for p in model["throttled"])))
    if model.get("pending"):
        hero.append('<span class="chip">待扩展采集：%s</span>'
                    % esc("、".join(p["label"] for p in model["pending"])))

    rec, cheap, fast = b4["recommended"], b4["cheapest"], b4["fastest"]
    hero.append('<div class="kpis">')
    if rec:
        hero.append(_kpi("推荐方案", "%s ¥%d" % (rec.code or rec.seat_class, round(rec.price)),
                         "%s→%s · 门到门约 %s" % (rec.dep_time, rec.arr_time,
                                                  hm(score.door_to_door(rec, cfg)))))
    if cheap:
        hero.append(_kpi("最省钱", "%s ¥%d" % (cheap.code or cheap.seat_class, round(cheap.price)),
                         "门到门约 %s" % hm(score.door_to_door(cheap, cfg))))
    if fast:
        hero.append(_kpi("最快", "%s %s" % (fast.code or fast.seat_class,
                                            hm(score.door_to_door(fast, cfg))),
                         "¥%d" % round(fast.price)))
    if b4.get("reschedule_save"):
        hero.append(_kpi("改期可省", "−¥%d" % b4["reschedule_save"],
                         "改到 %s 出发" % b4["reschedule_date"][5:]))
    elif b4.get("reschedule"):
        hero.append(_kpi("改期", "无更低价", b4["reschedule"]))
    hero.append("</div></header>")

    # 第一块
    s1 = ['<section><h2><span class="no">一</span>目标日各家票价</h2>',
          '<p class="lead">机票逐航班、火车票逐车次。飞猪 / 同程 / 携程 / 去哪儿 / 美团 / 航司官网 六列并排，'
          '没取到价的留 —，不用日历价冒充航班明细。</p>']
    if b1["flights"]:
        def _pc(txt, x):
            if txt in ("—", "") or not txt:
                return "—"
            tip = "裸价 %s ＋ 机建燃油 %s（%s）" % (x.get("裸价"), x.get("机建燃油"),
                                                x.get("机建燃油明细") or "—")
            return '<span title="%s">%s</span>' % (esc(tip), esc(txt))

        rows = [(('<a href="%s" target="_blank" rel="noopener">%s</a>'
                  % (esc(x["链接"][:300]), esc(x["航班"]))) if x["链接"] else esc(x["航班"]),
                 x["航司"], x["起飞→到达"], x["机场/航站楼"], x["时长"],
                 _pc(x["飞猪"], x), _pc(x["同程"], x), _pc(x["携程"], x),
                 _pc(x["去哪儿"], x), _pc(x.get("美团", "—"), x), _pc(x.get("航司官网", "—"), x),
                 x["最低渠道"], x["价差"], x["退改"])
                for x in b1["flights"][:40]]
        s1.append("<h3>机票（%d 条）</h3>" % b1["flights_all_n"])
        s1.append(table(["航班", "航司", "起飞→到达", "机场/航站楼", "时长", "飞猪",
                         "同程", "携程", "去哪儿", "美团", "航司官网",
                         "最低渠道", "价差", "退改"],
                        rows, numeric={4, 5, 6, 7, 8, 9, 10}))
        s1.append('<p class="note"><b>悬停价格</b>可看逐段税费明细（裸价 + 机建燃油）。'
                  '<br><b>飞猪</b>为券后价（深链参数 <code>afterPromotionPriceSearch</code>，需领券），'
                  '<b>同程</b>是<b>展开全部供应商后取最低</b>（同一航班实测 3~15 个供应商，'
                  '列表直显的「起」价会跳），两者裸价都不含税。'
                  '<br><b>携程</b>为列表「起」价，结算页已验机建 50 + 燃油 150 = 200。'
                  '<br><b>去哪儿</b>同为列表「起」价，<b>详情页已确认「以下价格不含机建燃油」</b>'
                  '（JD5161 裸价 360 + 200 = 560，与飞猪/同程同价）；'
                  '采集来自触屏页 <code>m.flight.qunar.com</code>，有效期 180 分钟。'
                  '<br><b>美团</b>只回 6 条「精选」（非全集），展示价按税前推定（到手 = 展示价 + 机建燃油）。'
                  '<br><b>航司官网</b>为官网列表「起」价（九元 / 首都 / 春秋 / 祥鹏，一家一份采集，90 分钟有效），'
                  '同班多家同售按航班号取低。'
                  '<br><b>%s</b>（估算，最终以下单结算页为准）。'
                  '<br>退改：来自<b>同程展开后的运价</b>（标了来源）；飞猪/携程不回该项，'
                  '没有的航班留 —。<b>行李额本版不比较</b>（用户 2026-12-10 决定），'
                  '需要时请在下单页自行确认。'
                  '<br>多源价差 >%d%% 标 ⚠：常见于「券后特价 vs 正常折扣」，'
                  '<b>不擅自取低</b>，建议以官方 App 为准。</p>'
                  % (esc(taxes.describe()),
                     int(config.load().get("pricing", {}).get("cross_source_warn_pct", 5))))
    else:
        s1.append('<div class="callout warn">机票：本次没拿到目标日报价。原因见文末平台状态，'
                  '采样记录里有 status_detail 与原始响应定位。</div>')
    if b1["rails"]:
        rows = [[x["车次"], x["起→到"], x["历时"], x["12306 官方价"], x["OTA 加价"],
                 x["余票"], x["席别价"]] for x in b1["rails"][:24]]
        s1.append("<h3>火车票（%d 趟）</h3>" % b1["rails_all_n"])
        s1.append(table(["车次", "起→到", "历时", "12306 官方价", "OTA 加价", "余票", "各席别价"],
                        rows, numeric={4}))
        s1.append('<p class="note">票价口径：12306 官方价（国家定价，不做波动分析）。'
                  'OTA 加价需携程/同程接入后才能算，本轮留 —。</p>')
    else:
        s1.append('<div class="callout warn">火车票：本次没拿到。若出发日超 15 天预售期，'
                  '12306 明确回「未开售」，不静默给空。</div>')
    s1.append("</section>")

    # 第二块
    s2 = ['<section><h2><span class="no">二</span>价格波动（两套，分开写）</h2>']
    s2.append("<h3>2a 未来日期低价日历</h3>")
    if b2a["series"]:
        s2.append(chart(b2a["series"], label="未来低价日历"))
        rows = [[x["date"], money_str(x["price"]), "+".join(x["sources"]),
                 "抽样" if x["sampled"] else "日历"] for x in b2a["series"][:45]]
        s2.append(table(["日期", "最低价", "来源", "口径"], rows, numeric={1}))
        s2.append('<p class="note">%s。低价日历是「哪天走更便宜」，不是航班明细。</p>' % esc(b2a["note"]))
    else:
        s2.append('<div class="callout warn">2a 没拿到：同程日历端点未验证（默认关闭），'
                  '飞猪抽样也没返回可用价。查最近 3 天可看第三块。</div>')

    s2.append("<h3>2b 同一出发日历史走势（近 7 天）</h3>")
    dlt = b2b.get("delta") or {}
    if dlt.get("text"):
        cls = "up" if dlt.get("kind") == "rise" else (
            "down" if dlt.get("kind") == "drop" else "")
        s2.append('<div class="callout"><b>对比上次</b>：<span class="%s">%s</span></div>'
                  % (cls, esc(dlt["text"])))
        if (dlt.get("days") or 0) >= 2 and dlt.get("high") is not None:
            s2.append('<p class="note">近 %d 个查询日区间：最高 %s / 最低 %s'
                      '（涨跌未过阈值时只标持平，避免小波动制造噪音）</p>'
                      % (dlt["days"], money_str(dlt["high"]), money_str(dlt["low"])))
    if b2b["series"]:
        s2.append(chart(b2b["series"], x_key="ts", label="历史走势"))
        s2.append(table(["查询时间", "机票最低"],
                        [[x["ts"], money_str(x["price"])] for x in b2b["series"]],
                        numeric={1}))
        s2.append('<p class="note">来源：%s（可手改）。%s去哪儿趋势图属 P2，未接入前以本文件为准。'
                  '历史只统计「到手价」口径记录——旧记录是裸价，混进来会画出假走势。</p>'
                  % (esc(b2b["source"]), (esc(b2b["note"]) + "。") if b2b.get("note") else ""))
    else:
        s2.append('<div class="callout">%s</div>' % esc(b2b["note"]))
    s2.append("</section>")

    # 第三块
    s3 = ['<section><h2><span class="no">三</span>前后 %d 天的替代选择</h2>'
          % ((len(b3["days"]) - 1) // 2),
          '<p class="lead">每天给：机票最低含税价 / 火车最低价 / 有没有票 / 与目标日差额。</p>']
    rows = []
    marks = set()
    for d in b3["days"]:
        cell_date = d["date"] + ("　★" if d["date"] == b3["target"] else "")
        if d["date"] == b3["target"]:
            marks.add(cell_date)
        rows.append([cell_date, money_str(d["flight_min"]) + ("*" if d.get("flight_is_calendar") else ""),
                     money_str(d["rail_min"]),
                     (d["has_rail"] or "—"), _delta_cell(d.get("flight_min_delta")),
                     _delta_cell(d.get("rail_min_delta"))])
    s3.append(table(["日期", "机票最低", "火车最低", "火车有票", "机票差额", "高铁差额"], rows,
                    numeric={1, 2}, marks=marks))
    s3.append('<p class="note">差额 = 该日 − 目标日；负值（绿色）表示更便宜。'
              '「未开售」= 超 12306 预售期，不是没票；*＝该日没查航班明细，取低价日历最低价。</p></section>')

    # 第四块
    s4 = ['<section><h2><span class="no">四</span>结论</h2><div class="concl">']
    if rec:
        s4.append('<div class="row"><div class="t">推荐</div><div><b>%s</b>（%s %s→%s，'
                  '<b>¥%d</b>，门到门约 %s）</div></div>'
                  % (esc(rec.code or rec.seat_class), esc(rec.dep_point), esc(rec.dep_time),
                     esc(rec.arr_time), round(rec.price), hm(score.door_to_door(rec, cfg))))
        if b4["reason"]:
            s4.append('<div class="row"><div class="t">不是最便宜？</div><div>%s</div></div>'
                      % esc(b4["reason"]))
        if cheap:
            s4.append('<div class="row"><div class="t">最省钱</div><div>%s ¥%d（门到门 %s）</div></div>'
                      % (esc(cheap.code or cheap.seat_class), round(cheap.price),
                         hm(score.door_to_door(cheap, cfg))))
        if fast:
            s4.append('<div class="row"><div class="t">最快</div><div>%s ¥%d（门到门 %s）</div></div>'
                      % (esc(fast.code or fast.seat_class), round(fast.price),
                         hm(score.door_to_door(fast, cfg))))
    else:
        s4.append('<div class="callout warn">没有可用报价 —— 不给假方案。'
                  '请看下方平台状态与采样记录定位原因。</div>')
    if b4["reschedule"]:
        s4.append('<div class="row"><div class="t">改期</div><div>%s</div></div>'
                  % esc(b4["reschedule"]))
    s4.append('<div class="row"><div class="t">中转</div><div>%s</div></div>'
              % esc(b4["transfer_hint"] or "—"))
    s4.append('<div class="row"><div class="t">口径</div><div>门到门 = 在途 + 飞机 120min／'
              '高铁 40min 的机场车站流程时间；两端市内接驳未计入（无地图数据，不估算）。'
              '综合排序 = 到手价 + 门到门分钟 × %.1f 元/分钟。</div></div>'
              % float(cfg.get("score", {}).get("time_value_per_min", 1.0)))
    s4.append("</div></section>")

    # 平台状态
    s5 = ['<section><h2><span class="no">附</span>平台状态与采样记录</h2>',
          '<p class="lead">一个平台挂了不影响其他 —— 这就是解耦的价值。'
          '每平台每次采样都落一份 JSON，定位「改版/登录墙/选择器失效」。</p>']
    rows = [[p["label"], _status_pill(p["status"]), str(p["offers"]),
             "%.1fs" % (p["elapsed_ms"] / 1000), esc(p["detail"] or p["error"] or "—"),
             ("<code>%s</code>" % esc(p["sample_path"])) if p["sample_path"] else "—"]
            for p in model["platforms"]]
    s5.append(table(["平台", "状态", "条数", "耗时", "说明", "采样记录"], rows))
    if model["warnings"]:
        s5.append("<h3>需要注意</h3><ul>%s</ul>"
                  % "".join("<li>%s</li>" % esc(w) for w in model["warnings"]))
    if model["login_gate"]:
        s5.append('<div class="callout warn">需要登录 / 配置凭据：%s —— 登录类平台在 Edge 登录后从断点续查；'
                  'Token 类平台（如美团）配置对应环境变量后需新开终端或重启 WorkBuddy 再重跑。'
                  '已查到的结果保留展示，不重跑已完成平台。</div>'
                  % esc("、".join(p["label"] for p in model["login_gate"])))
    if model.get("pending"):
        s5.append('<div class="callout">待扩展采集：%s —— 这些平台脚本层被 432/校验拦，'
                  '只有真 Edge（扩展）能查到。携程 / 去哪儿应由技能默认先采；航司官网默认不采集，'
                  '如经用户确认触发采集后，落到 <code>tools/.ticket_samples/extension/</code> '
                  '即自动参与比价；过期（默认 180 分钟）不掺进本轮结论。</div>'
                  % esc("、".join("%s（%s）" % (p["label"], p["detail"][:50])
                                 for p in model["pending"])))
    if model.get("throttled"):
        s5.append('<div class="callout">被风控/入口失效：%s —— 这类不需要登录，'
                  '等一会儿或换网络再跑即可；每次都有 raw 快照留证，按 '
                  '<code>references/sampling.md</code> 判断是风控变了还是入口没了。</div>'
                  % esc("、".join("%s（%s）" % (p["label"], p["detail"][:40])
                                 for p in model["throttled"])))
    s5.append('<p class="note">%s</p>' % esc(capture.POLICY_NOTE))
    s5.append('<p class="note">%s。内置浏览器（WorkBuddy Browser）与 Playwright 自带 Chromium '
              '已被策略禁用：它们的指纹会被风控拦，采样结论对你不成立。</p>'
              % esc(bpolicy.describe()))
    s5.append("</section>")

    css = ""
    try:
        with open(CSS_PATH, "r", encoding="utf-8") as f:
            css = f.read()
    except Exception:
        css = "body{font-family:sans-serif;margin:24px}"

    return ("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<title>%s → %s 票价 %s</title><style>%s</style></head><body><div class=\"wrap\">"
            "%s%s%s%s%s%s"
            "<footer>只查询不下单 · 不存账号密码 · 价格随库存浮动，下单前请以官方 App 为准</footer>"
            "</div></body></html>") % (
        esc(r["from"]), esc(r["to"]), esc(model["dep_date"]), css,
        "".join(hero), "".join(s1), "".join(s2), "".join(s3), "".join(s4), "".join(s5))


def _kpi(k: str, v: str, m: str) -> str:
    return ('<div class="kpi"><div class="k">%s</div><div class="v">%s</div>'
            '<div class="m">%s</div></div>') % (esc(k), esc(v), esc(m))
