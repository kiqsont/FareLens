---
name: FareLens
description: 出行票务比价（机票+火车票）。当用户说「查票」「比价」「查交通票」「看机票高铁」「广州到成都怎么走」「各平台票价」，或给出「出发地+目的地+日期」时使用。流程：解析输入 → 并发调度各平台 provider（飞猪机票 / 12306 火车票 / 同程 / 携程 / 去哪儿 / 美团 / 航司官网）→ 输出四块（目标日各家票价 / 价格波动 / 前后三天替代 / 结论）→ 写业务历史（可手改 MD）+ 采样记录（每平台每次一份 JSON）+ 带曲线的单文件 HTML 报告。只查询不下单、不存账号密码；单平台失败不影响其他平台。
---

# 出行票务查询（`FareLens`）

你说「查询从广州到成都的各平台交通票」，它去各家把当天的票查一遍，
给出「坐哪班、哪天走、有没有更便宜的走法」，并存业务历史 + 带曲线的 HTML 报告。

**只查询，不下单/不支付/不占座/不抢票。不存账号密码。**

> 安装、依赖、排障见 `README.md`；各平台实测细节见 `references/`。

## 什么时候用

触发词：`查票` `比价` `查交通票` `看机票高铁` `广州到成都怎么走` `各平台票价`，
以及任何含「出发地 + 目的地 + 日期」的自然语言。

## 一、输入解析（不追问，能默认就默认）

| 字段 | 来源 | 缺省 |
|---|---|---|
| 出发地 | 句中提取 | **默认「广州」**，不追问 |
| 目的地 | 句中提取 | **必须**，缺了追问 |
| 日期 | "周五 / 明天 / 12-20 / 2026-12-20" | 缺了追问；相对日期换算后**回述确认** |
| 人数 | 句中提取 | 1 成人 |
| 舱位 | 句中提取 | 经济舱 |
| 机场 | 不指定 | 全城所有机场（广州 = 白云 T1/T2/T3；成渝多机场并列） |

## 二、执行（先采集，再一条命令跑完）

**默认流程（每次查询按顺序做）**：

1. **预采集 携程 / 去哪儿（默认动作，不用先问用户）**：检查 `tools/.ticket_samples/extension/` 是否有当前「出发-到达-日期」且未过期的 `ctrip`、`qunar` 采集（TTL 各 180 分钟）；缺哪个就先用 Edge 扩展采哪个（操作见第八节），两个都新鲜就直接跳过。
2. **航司官网：默认不采集**。不要主动打开官网；只有用户明确要求、或确有必要（其他来源缺失、需要官网价补位）时才触发，且**采集前必须先向用户说明**（采哪几家、为什么、怎么采），得到确认后再采。
3. **美团**：配置了 `MEITUAN_HT_TOKEN` 就默认参与（cli 自动查）；没配置则照常跑其他平台，并在回复中明确说明「未配置 MEITUAN_HT_TOKEN，本次未纳入美团」——报告也会写明原因。
4. 跑命令：

```bash
cd <技能所在目录>
python cli.py --from 广州 --to 成都 --date 2026-12-20
```

常用参数：`--window N`（前后 N 天，默认 3）、`--calendar-days N`（2a 日历天数，默认 30，0=关）、
`--only fliggy,rail12306`（只跑指定平台）、`--no-history`、`--no-report`、`--json`、`--debug`；
完整参数以 `python cli.py --help` 为准。

跑完得到：控制台四块、`tools/.ticket_reports/*.html`、`tools/.ticket_history/<出发>-<到达>.md`、
`tools/.ticket_samples/<日期>/*.json`。用户要「看图 / 曲线」时用 `present_files` 给出 HTML 路径。

## 三、输出四块（顺序固定，不许重排）

**价格口径**：飞猪 `ticketPrice` 等列表价多为**裸票价**，不含机建燃油。
一律按三段式呈现：`裸价 ＋ 机建燃油（core/taxes.py 估算）＝ 到手价`；
**排序、推荐、历史、报价比对全部用「到手价」**，裸价只作溯源列。
税费档位以 `config.json > pricing.taxes` 为唯一来源，**中转/经停逐段算**（Σ(50+该段燃油)），
细节与对账表见 `references/pricing.md`。

**第一块 · 目标日各家票价**
- 机票逐航班：航班 / 航司 / 起飞→到达 / 机场航站楼 / 时长 / **裸价 / 机建燃油 / 到手价(估)** / 同程 / 携程 / 去哪儿 / 最低渠道 / 含行李 / 退改
- 火车票逐车次：车次 / 起→到 / 历时 / **12306 官方价** / OTA 加价 / 余票
- 未接入的平台列留 `—`，**不许用日历价冒充航班明细**，也不许编造时刻

**第二块 · 价格波动（两套分开写）**
- `2a` 未来日期低价日历（默认 30 天）：标注**抽样非全集**，目标日以第一块单日精确查为准
- `2b` 同一天历史走势（近 7 天）：去哪儿趋势图未接入时用业务历史文件；历史不足直说「需积累」

**第三块 · 前后三天的替代选择**：每天给 机票最低 / 火车最低 / 有没有票 / 与目标日差额（`未开售` ≠ 没票）

**第四块 · 结论**：推荐方案（含「为什么不是最便宜那班」）/ 最省钱 / 最快 / 改期建议 / 中转提示
> 门到门 = 在途 + 飞机 120min、高铁 40min 的机场车站流程时间；两端市内接驳没有地图数据就不估算（配置显式给 0）。
> 综合排序 = 到手价 + 门到门分钟 × `time_value_per_min`（默认 1 元/分钟），可解释、可调。

## 四、平台能力与降级

| 平台 | 覆盖 | 采集方式 | 登录 / 凭据 | 状态 |
|---|---|---|---|---|
| **飞猪 `flyai` CLI** | 机票全字段（含中转/深链），价格=券后裸价 | CLI | ✅ 体验模式免 Key | 默认开 |
| **12306 直连** | 余票 + 官方票价 | HTTP | ✅ | 默认开 |
| **同程** | 航班列表 ~36 条/天 + 全月低价日历 | Playwright + 系统 Edge（独立 headless profile） | ✅ 免登录（不依赖你的登录态） | 默认开 |
| **携程** | 航班列表（起价+折扣+机型） | 扩展采集（**默认自动采集**） | ⚠️ **需登录**（Edge 登录态） | 默认开 |
| **去哪儿** | 触屏 H5 列表（`minPrice`） | 扩展采集（**默认自动采集**，目标日单点） | ⚠️ **需登录**（Edge 登录态） | 默认开 |
| **美团** | 6 条「精选」航班 + 展示价 + dpurl 短链 | 官方 Token 端点 | ❌ 需 `MEITUAN_HT_TOKEN` | 默认开；有 Token 自动纳入，无 Token 跳过并说明原因 |
| **航司官网**（九元/首都/春秋/祥鹏） | 官网列表 + 票价（一家一个 tag） | 扩展采集（**默认不采集，可触发**） | ⚠️ **需登录**（Edge 登录态；校验指纹） | 按需：触发前先向用户说明 |

**不可逆铁律**（按此判断，不要临场发挥）：

| 情况 | 处理 |
|---|---|
| 携程 / 去哪儿 无有效采集 | 默认先用 Edge 扩展采当前航线+目标日一次再跑（不用先问用户）；采不到时标 `needs_capture`（其余平台照常），不阻断整体 |
| 只要经济舱 | 公务/头等/商务报价在 `providers/base.py` 丢弃（`normalize.econ_only`）；`--cabin` 只接受 `economy` |
| 某平台需登录 / 风控 | 仅停该平台，其余继续；报告标原因（`login_required` / `blocked`） |
| 某平台解析失败 | 标 `parse_error`，落采样记录，其余继续 |
| 12306 超 15 天预售期 | 明确「未开售」，不静默返回空 |
| 飞猪只回抽样 | 标「抽样非全集」，目标日补单日精确查；403 风控退避一次，仍拦只停飞猪 |
| 飞猪联程价不可信 | 联程 `ticketPrice` 可能等于首段票价 → 用 `--transport-no` 或分开查两段，按分腿到手价之和给结论，并写明需自提行李、跨票无衔接保障 |
| 去哪儿 `1999` | **风控/限流，不是没航班** → 标 `blocked`，绝不写「当天无票」 |
| 美团网页入口 | 301/303 已无入口，**别再用浏览器试**，只走官方 Token；未配置 `MEITUAN_HT_TOKEN` 时跳过本平台，回复与报告须写明「未配置环境变量」原因 |
| 美团价格脱敏 / 全篇脱敏 | 脱敏行剔除并计数，不猜数字；全篇脱敏 → `parse_error` + 留原文 |
| 航司官网 / 未采集 | **默认不采集**（报告注明「默认不采集，可触发」）；未采时记 `needs_capture`，**不是没航班**；只有用户要求或确有必要、且已先向用户说明后才触发采集；URL 直达优先 |
| 官网遇人机验证 | **先等 5 秒**；没过立即停手转人工（告知在哪个标签页操作），禁止连试/自行解验证 |
| 采集文件过期 | 超 TTL（默认 180 分钟，航司官网 90 分钟）不参与比价，标 `needs_capture`，不拿旧价当现价 |
| 列表「起」价 / 诱饵价 | 同程展开全部供应商取最低；已售罄/无票政策（`seats_left`）不进比价，报告报「剔除 N 条」 |
| 只有日历价没有明细 | 给价格 + 标「无明细」，不编造时刻 |
| 历史记录口径不一致 | 旧裸价记录排除在走势外并标注，不混画 |
| 连续失败 3 次 | 自动降级「本次跳过」，状态存 `tools/.ticket_samples/.fail_state.json` |
| 浏览器入口失效 | 记 `blocked` + 落地 URL + raw/截图，写「入口失效」而不是「无数据」 |
| 全部平台失败 | 报原因 + 指向采样记录，**不给假方案** |

平台专项细节（去哪儿/美团/航司官网/飞猪字段与风控特征）见 `references/platforms.md` 及各专项 md。

## 五、解耦契约（改一个平台不影响其他）

- 一平台一文件：`providers/<平台>.py` 装下该平台全部 URL、选择器、字段映射、风控特征
- 主流程零平台知识：`cli.py` 只读 `Offer` / `ProviderResult`，没有 `if 平台 == X`
- 异常不外溢：`Provider.safe_fetch()` 兜底，任何异常转 `status`
- 可单独运行、单独看采样：

```bash
python -m providers.fliggy    --from 广州 --to 成都 --date 2026-12-20 --debug
python -m providers.airline_site --from 广州 --to 成都 --date 2026-12-20
```

**新增平台 = 加一个 `providers/<name>.py` + 在 `providers/registry.py > _load_all()` 注册一行**，不改主流程与报告模板。

## 六、两套记录

- 业务历史：`tools/.ticket_history/<出发>-<到达>.md`，按航线 × 出发日追加，可手改；
- 采样记录：`tools/.ticket_samples/<日期>/`，每平台每次一份 JSON + 每日 `summary.md`，30 天清理。

两者的边界、字段与用法见 `references/sampling.md`（含「怎么用采样记录定位改版/风控」表）。

## 七、浏览器来源限制（只准用 Edge）

> **只准用 Edge；不准用 WorkBuddy 内置浏览器（IAB，`type: "desktop"`）；不准用 Playwright 自带 Chromium。**

| 层 | 谁执行 | 违规时 |
|---|---|---|
| 配置层 | `config.json > browser.backend / allow_bundled_chromium` | — |
| 脚本层 | `core/browser_policy.py::resolve()` → `core/browser.py` 启动前校验 | 抛 `BrowserPolicyError`，不静默回退；provider 记 `error`，只停本平台 |
| 会话层 | agent 开浏览器时 `select_agent_browser()` 只认 `type=extension` 的 Edge | 报错并让用户去开扩展，**绝不用内置浏览器顶替** |

原因：内置浏览器/无头 Chromium 的指纹会被风控拦（携程 `432 whaleguard`）；Edge 里有用户真实登录态；「被风控」的判断必须来自和用户同一只浏览器。对比证据见 `references/archive.md`。

自查：`python -m core.browser_policy`（① 只有内置 → 拒绝 ② 内置+Edge → 选 Edge ③ 只有 Chrome → 拒绝）。

## 八、扩展采集（携程 / 去哪儿 默认；航司官网按需）

脚本抓不到扩展会话，流程拆两段：**Agent 用 Edge 扩展打开列表页 → 落 capture JSON → `cli.py` 读盘比价**。

| 平台 | 默认是否采集 | 规则 |
|---|---|---|
| 携程 / 去哪儿 | **自动采集** | 每次查询前若无未过期采集就先采，不用先问用户；采不到按 `needs_capture` 处理，其余平台照常 |
| 航司官网（九元/首都/春秋/祥鹏） | **默认不采集** | 仅用户明确要求或确有必要时才触发；**触发前必须先向用户说明**（采哪几家、为什么、怎么采），确认后再采；报告固定注明「默认不采集，可触发」 |
| 美团 | 不涉及扩展采集 | 有 `MEITUAN_HT_TOKEN` 自动纳入；没有则跳过并在回复与报告中说明原因 |

**采集操作**

- **携程**：用 Edge 扩展打开 `https://flights.ctrip.com/online/list/oneway-<from>-<to>?depdate=YYYY-MM-DD&cabin=y_s&adult=1`；列表在 iframe 内，用视口截图逐行读（航司+时刻+价格，航班号可空），落盘 `--provider ctrip --prices-are bare`。
- **去哪儿**：用 Edge 扩展在移动视口打开 `https://m.flight.qunar.com/h5/flight/` → 填城市/日期 → 列表；读行时带上 `seats_left`（无票行会被剔除），落盘 `--provider qunar --prices-are bare`；只采目标日单点。
- **航司官网（仅在已向用户说明并确认后）**：`python -m providers.airline_site --url --search ...` 出直达链接，逐家采，落盘 `--provider airline_site --airline <tag>`；遇验证按 5 秒规则。

```bash
python tools/capture_write.py --provider qunar --from 广州 --to 成都 --date 2026-12-20 \
    --rows rows.json --prices-are bare --page-url "<采集页 URL>" \
    --complete false --note "只读首屏 12 行，未翻页"
python tools/capture_write.py --provider qunar --from 广州 --to 成都 --date 2026-12-20 --check
```

约定（`core/capture.py`）：
- 路径 `tools/.ticket_samples/extension/<provider>__<FROM>-<TO>__<date>__<HHMM>.json`；取最新一份，过期 `needs_capture`；
- `prices_are` 必须写 `bare`（裸价，补机建燃油）或 `gross`（已含税），不写就报错；
- `coverage.complete=false` 时报告标注「采集不完整」，不假装全集；
- 字段必填 `carrier / dep / arr / price`，选填 `code / discount / aircraft / baggage / refund / seats_left`（详见 `tools/capture_write.py`）；
- 为什么不用 DOM 抓：携程列表在 iframe 里、去哪儿吃签名/限流；视口截图 + 逐行读数是现阶段最可靠做法。

各平台完整步骤与坑：携程/去哪儿见 `references/platforms.md`、`references/qunar.md`；航司官网见 `references/airline_site.md`。

## 九、非目标

❌ 下单/支付/占座/抢票 ❌ 存账号密码 ❌ 酒店/门票/租车 ❌ 国际航线
❌ 深度中转优化（只给 1 个中转点） ❌ 承诺绝对最低价
