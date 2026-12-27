# 调研与变更归档

> 这里放**已废弃路线、一次性调研、历史变更日志**，不参与运行，也不要求 Agent 阅读。
> 当前有效的事实与操作手册见 `platforms.md`、`qunar.md`、`meituan.md`、`airline_site.md`。

## 一、携程移动 H5 431 复验（2026-12-11，已放弃）

JiPiao 用的是移动 H5 `m.ctrip.com/html5/flight/taro/first?...`。实测换这个入口不再吃 432
（PC 列表 `flights.ctrip.com/online/list` → 432；H5 → 200/77KB），**但 H5 应用起不来**：

| 试法 | 结果 |
|---|---|
| `headless=True` + `mobile=True`（Edge） | 页面「服务器发生异常，请稍后再试」，正文仅 373 字符 |
| `headless=False` + `mobile=True` | 同上（不是无头被识别） |
| 全新 profile（排除 cookie 干扰） | 同上；`restapi/soa2/10290/createclientid` 连续 431 ×9 |
| 加 stealth（platform/vendor/WebGL 改 Apple） | 同上，仍 431 |
| `mobile=False`（桌面 UA） | H5 不渲染，也不发任何航班请求 |

结论：卡点是 `createclientid` 拿不到客户端 id（携程自有风控码，与 432 whaleguard 不是一套）。
**维持 PC 列表页 + 扩展采集**；要再试只能真机抓包拿合法 client id。

## 二、去哪儿调研归档（2026-12-11）

### 2.1 原判断错在哪

2026-12-10 只打了两个地址都 302 回首页，于是误判「入口失效」：`flight.qunar.com/site/oneway_list.htm` 确实死了，但 `touch.qunar.com/` 只是根路径 302，业务子路径活着。PC → 触屏 H5 换域，必须带移动 UA。

### 2.2 老接口与新接口

- 老接口 `GET flight.qunar.com/touch/api/domestic/wbdflightlist`：200 但 `flights` 恒 `[]`，属软拦截（需 `_m_` + `Bella` + 指纹）
- 新接口 `POST touch.qunar.com/flight/api/touchInnerList`：不带 `Bella` 回 `{"bstatus":{"code":1999,"status":1999,"msg":"没有查询到符合条件的航班"}}`——`1999` 是风控码，**不是没航班**
- `Bella` 由页面注入变量（`nShirley` / `piccoloT` / `june_v`）经 OB 混淆 JS 算出，纯 HTTP 补环境成本极高

### 2.3 GitHub 仓库评审

| 仓库 | 状态 | 结论 |
|---|---|---|
| **`yangka1212/JiPiao`**（MIT） | 可用 | 唯一值得参考：触屏入口 + `touchInnerList` 拦截 + token 复用 + 价格解析 |
| `JaneNSea/airticket_crawler` | 半死 | 主路径仍是死的 `oneway_list.htm`；备用接口 404 |
| `particle128/qunar-flight-reminder`（2015） | 死 | 接口全废 |
| `blueboy888/Qunar`（2019） | 仅参考 | JS 逆向练手，关键代码已删 |
| `zoyoy1203/qunarApi` / `factden/qunar-hotel-reviews-scraper` | 无关 | 酒店，不碰机票 |
| `api-evangelist/qunar-com`（2026-10） | 空壳 | 反证：去哪儿没有公开 API |
| `luffySAMA/QunarExportPlugin`（2018） | 死 | 页面结构已变 |

### 2.4 JiPiao 方案 B（未实施）

架构：httpx 优先 + 浏览器兜底——浏览器开列表页拿 `Bella` → 拦截 `touchInnerList` 存 headers/body/cookies → 20 小时内 httpx 复用 token → 1999 或过期再开浏览器。三个坑：价格只认 `minPrice`（`data` 是二次转义 JSON）；全局约 5 分钟/次频率墙；token 约 20–24h 但风控是限流型。冲突点：它用自带 Chromium + iPhone 伪装/WebGL 补丁，违反「只准真 Edge」。**未采纳，仅归档。**

### 2.5 市面工具

Thunderbit（Chrome 扩展，人工导出）、Apify / Bright Data / SerpApi / Octoparse（均无去哪儿机票覆盖）、去哪儿开放平台（面向供应商，需资质，无自助 API）、聚合数据/阿里云市场（中航信口径，不含 OTA 券后价）——结论：没有「调一个 API 就拿去哪儿机票价」的东西。

### 2.6 落地记录与一次性验证（2026-12-11）

- 方案 A 落地改动：`providers/qunar.py` 改 capture 读取型；新增 `tools/capture_write.py`；`config.json` 开 qunar（`mode=extension`、`capture_ttl_min=180`、`mobile=true`）；`cli.py` 与 `report_html.py` 加去哪儿列
- 已验证行为：4 行采集 `prices_are=bare` → `ok`、到手价=裸价+200、最低渠道=去哪儿；无采集 → `needs_capture`；`complete=false` → 报告标「采集不完整」；缺航班号 → 按「航司+起飞时刻」匹配；无票行按 `seats_left` 剔除并报数
- 踩坑：`capture.save()` 的 `setdefault("schema",1)` 晚于 `validate()` → `capture_write.py` 构造数据时显式写 `"schema": capture.SCHEMA`
- 首次真采（2026-12-11 01:08）：`m.flight.qunar.com/h5/flight/` 免登录可开（`touch.qunar.com` 在真 Edge 里会跳登录页）；JD5161 详情页明写「以下价格不含机建燃油」；到手价 飞猪/同程/去哪儿均为 ¥560；桌面视口一屏约 8 行，滚动用拖拽；列表会变（AQ1115 ¥479→¥429），顶部日历条 12-20 = ¥360 可作完整性校验
- 修复 bug：`cli.py` 「各平台最低价」原只从行胜出报价聚合，并列最低会漏计；改为行内存 `_by_provider` 再聚合

### 2.7 平台状态更正记录

2026-12-10 曾判定去哪儿「入口已废」、美团「网页入口失效」、航司官网「未接」；2026-12-11 复验更正为：
去哪儿走触屏子路径 + 扩展采集；美团只剩官方 Token 接口；航司官网走扩展采集（`--url` 出采集页 → 真 Edge 读数 → `capture_write.py` 落盘）。
> 本段仅作历史记录，当前状态以 `platforms.md` 总表为准。

## 三、美团 GitHub 调研（2026-12-11）

`yuesong-feng/Scrawler`（2020，Selenium，目标页已 301/303）、`dengmeiluan/ticket-monitoring` 与 `zhanglong-ustc/flight-price-monitor`（五渠道均不含美团）、`luffy666code/meituan-travel-mcp`（实为飞猪数据换皮）——未见可用开源实现。
