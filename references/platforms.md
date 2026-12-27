# 平台能力与调用方式（实测记录）

> 最近核对：2026-12-12。本文只记录「事实与接触点」，实现细节在 `providers/<平台>.py`，专项见对应 md。
> 采集策略：携程 / 去哪儿默认自动采集；航司官网默认不采集、按需触发（采前先向用户说明）；美团有 Token 自动纳入，无 Token 报告说明原因。
> 历史调研与已废弃路线见 `archive.md`。

## 总表

| 平台 | 覆盖 | 采集方式 | 依赖 / 登录 | 状态 |
|---|---|---|---|---|
| **飞猪 `flyai` CLI** | 机票全字段（含中转/深链）；价格=券后裸价 | CLI | 体验模式免 Key | 默认开 `fliggy.py` |
| **12306 直连** | 火车票余票 + 官方票价 | HTTP | 免登录 | 默认开 `rail12306.py` |
| **同程** | 航班列表 ~36 条/天 + 全月低价日历；展开后取全供应商最低 | Playwright + 系统 Edge（独立 headless profile） | 免登录（不依赖你的登录态） | 默认开 `tongcheng_calendar.py` |
| **携程** | 航班列表（起价+折扣+机型） | 扩展采集（**默认自动采集**） | **需登录**（Edge 登录态） | 默认开 `ctrip.py` |
| **去哪儿** | 触屏 H5 列表（`minPrice`） | 扩展采集（**默认自动采集**） | **需登录**（Edge 登录态） | 默认开 `qunar.py`，只做目标日单点 |
| **美团** | 6 条「精选」航班 + 展示价（税前推定）+ dpurl 短链 | 官方 Token 端点 | 需 `MEITUAN_HT_TOKEN` | 有 Token 自动纳入；无 Token 跳过并说明原因 |
| **航司官网**（九元/首都/春秋/祥鹏） | 官网列表 + 票价 | 扩展采集（**默认不采集，可触发**，一家一个 tag） | **需登录**（Edge 登录态；校验指纹） | 按需触发，采前先向用户说明 |

## 三条硬结论

1. **官方 ≠ 机器可读**：问答式接口只作人工核验入口，不当数据源。
2. **只有飞猪是结构化且免 Key 的官方机票源**，机票主力就是它。
3. **火车票票价只有 12306 给**（OTA 加价需另采，目前留 `—`）。

## 飞猪 `flyai`

```bash
flyai search-flight --origin 广州 --destination 成都 --dep-date 2026-12-20 --seat-class-name economy
flyai search-flight --origin 广州 --destination 成都 --dep-date-start 2026-12-17 --dep-date-end 2026-12-23
```

- 返回 `data.itemList[]`：`journeys[0].segments[]`（中转即多段）、`totalDuration`、`ticketPrice`、`jumpUrl`、`tags`、顶层 `systemMessage`
- 关键字段：`marketingTransportNo` / `marketingTransportName` / `depDateTime` / `arrDateTime` / `depStationName`+`depTerm` / `quantity` / `seatClassName`
- **体验模式**带 `systemMessage`「部分结果受限」→ 如实标注
- **`ticketPrice` 是券后裸票价**（深链参数 `afterPromotionPriceSearch:true`）：不含机建燃油，需在飞猪领券；到手价必须补 `core/taxes.py`
- **日期范围查询只回 ~10 条**（抽样非全集）→ 目标日必须单日查，2a 日历标注「抽样」
- **有 QPS 限流**：并发单日查会吃 `MCP HTTP 429` → 退避重试（3s/6s/9s）
- **会升级成风控**：高频反复查会吃 `MCP HTTP 403`（风控，不是 Key 问题）→ 8s 退避一次，仍拦标 `blocked`、只停飞猪
- 自我保护：`fliggy.min_interval_s` 默认 1.5s、`window_workers=1` 不并发；单日约 1.3s，范围约 1.7s

## 12306 直连（免登录）

```text
GET /otn/leftTicket/init                       ← Cookie 预热（必做）
GET /otn/leftTicket/queryZ?leftTicketDTO.train_date=..&from_station=..&to_station=..&purpose_codes=ADULT
GET /otn/leftTicket/queryTicketPrice?train_no=..&from_station_no=..&to_station_no=..&seat_types=..&train_date=..
```

- **端点后缀会变**：`queryZ/queryG/queryA/...` → 先打 `queryZ`，返回体带 `c_url` 再打真实端点
- **城市主站码聚合全市车站**：`广州=GZQ` 回广州南/广州东/广州白云；`成都=CDW` 回成都东/成都南
- 行字段下标：`2` train_no、`3` 车次、`6/7` 起止站电报码、`8/9` 起止时刻、`10` 历时、`11` 可订、`16/17` from/to_station_no、`35` seat_types
- 余票下标：`30` 二等、`31` 一等、`32` 商务、`33` 优选一等、`28` 硬卧、`29` 硬座、`23` 软卧、`26` 无座、`25` 特等、`21` 高软、`24` 软座
- 余票语义：`有` 充足、`无` 售罄、数字=余张、`*` = **未开售**（不是售罄）、`--` 无此席别
- **票价单位坑**：带 `¥` 的是元；不带 `¥` 的席别（如商务座 `18700`）是**角**，除 10；`MIN`/`OT` 是汇总字段要滤掉
- **预售期 15 天**，超期明说「未开售」；站点表本地缓存 7 天；票价查询并发 4 封顶

## 同程（浏览器）

入口（直接拼 URL，不用填表单）：

```
https://www.ly.com/flights/itinerary/oneway/{FROM_IATA}-{TO_IATA}
  ?date=YYYY-MM-DD&from={中文出发}&to={中文到达}&fromairport=&toairport=&p=&childticket=0,0
```

- 免登录、纯 GET、一次页面同时给**航班列表 + 全月低价日历**（日历一次覆盖约一个月）
- 解析：行 = `.flight-item` 的 innerText（按 token 顺序取，航司名用全角 `｜` 取最后一段）；日历 = 节点文本 `/^(\d{2}-\d{2})\s*周[一二三四五六日]\s*¥(\d+)$/`
- 航司代码含数字字母（`3U/9C/8L`），正则 `(?:[A-Z]{2}|[0-9][A-Z]|[A-Z][0-9])\d{3,4}`
- 列表懒加载，要滚 3~6 屏；价格是**最低舱位「起」价（裸价）**，需补税
- **展开全部供应商取最低**：同一航班有 3~15 个供应商，价格可差一倍；一次批量点开 `.btn-select` 再逐个读 innerText，块内**最后一个 ¥数字**才是票价（前面的 ¥ 可能是退改费）
- 按钮坑：`span.btn-select` 内含 `display:none` 的「立减0」，按文本「选择」匹配会全部失手，必须按 class 选
- 只比经济舱；展开后顺带拿到**退改**（行李额不比较）；中转行本版不解析

## 携程（扩展采集）

```
https://flights.ctrip.com/online/list/oneway-{from}-{to}?depdate=YYYY-MM-DD&cabin=y_s&adult=1
```

- 脚本层（无头 Edge）吃 `HTTP 432 whaleguard`；真 Edge（扩展）正常 → 走「扩展采集 → 落盘 → 主流程读盘」
- 列表在 **iframe** 里：DOM 快照只给外层导航，读数是「视口截图 + 逐行读」；列表页**不显示航班号**，capture 里 `code` 可空，主流程按「航司+起飞时刻」匹配
- 价格口径（已对账）：列表价=裸价（¥340起）；结算页 `成人 ¥340 + 金牌服务包 ¥48 + 机建 ¥50 + 燃油 ¥150`，到手 340+200=540，与 `core/taxes.py` 一致（服务包为可选附加，不计入）
- 边界：只覆盖首屏 + 1~2 次翻页（8~20 行）→ `coverage.complete=false`；价格实时变动，过期（默认 180 分钟）不参与比价
- 移动 H5 路线（`m.ctrip.com`）的 431 失败复验见 `archive.md`

## 去哪儿 / 美团 / 航司官网

- **去哪儿**：触屏 H5 活着，但接口有 `Bella` 签名墙 → 扩展采集，只做目标日单点；详见 `qunar.md`
- **美团**：网页入口 301/303 已废，只能走官方 Token 端点；详见 `meituan.md`
- **航司官网**（九元/首都/春秋/祥鹏）：搜索接口挂浏览器指纹 → 扩展采集，一家一个 tag；详见 `airline_site.md`

## 复验与排障

- 单平台复验命令见各专项 md（`qunar.md` / `meituan.md` / `airline_site.md`）；`python -m providers.<平台> --from 广州 --to 成都 --date 2026-12-20`
- 任一失败 → 看 `tools/.ticket_samples/<今天>_summary.md` 的状态列，再看对应 JSON 的 `status_detail`
- 浏览器来源硬规矩（只走 Edge）与实测对比见 `README.md` / `SKILL.md` 与 `archive.md`
