# FareLens · 出行票务比价 Skill

一个给 AI Agent / 命令行用的「机票 + 火车票」多平台比价技能：说一句话（**出发地 + 目的地 + 日期**），并发查飞猪、12306、同程、携程、去哪儿、美团、航司官网，输出固定四块结果（目标日各家票价 / 价格波动 / 前后三天替代 / 结论），并生成可追溯的业务历史与单文件 HTML 报告。

> **只查询，不下单 / 不支付 / 不占座 / 不抢票；不存账号密码。** 价格一律按「裸价 + 机建燃油 = 到手价」口径比对。

## 它解决什么

- **口径统一**：各平台统一换算成「到手价」再排序，避免「列表 360、结算 600」。
- **多源并发 + 单平台隔离**：一家失败、被风控或要登录，只停这一家，报告写明原因。
- **不编造**：没查到的写「未接入 / 未开售 / 被风控 / 需采集」，不用日历价冒充航班明细。
- **可解释的推荐**：综合排序 = 到手价 + 门到门耗时 × 时间价值（默认 1 元/分钟，可在 `config.json` 调整）。

## 平台支持

| 平台 | 采集方式 | 登录 / 凭据 | 默认 | 备注 |
|---|---|---|---|---|
| 飞猪 | `flyai` CLI（`npm i -g @fly-ai/flyai-cli`） | ✅ 免登录（体验模式免 Key） | 开 | 主力源，价格为券后裸价，需补税费 |
| 12306 | 纯 HTTP 直连 | ✅ 免登录 | 开 | 余票 + 官方票价权威源；超 15 天预售期报「未开售」 |
| 同程 | Playwright 驱动系统 Edge（独立 headless profile） | ✅ 免登录（不依赖你的登录态） | 开 | 航班列表 + 全月低价日历 |
| 携程 | 扩展采集（**默认自动采集**） | ⚠️ **需登录**（用你已登录的 Edge 会话） | 开 | 脚本层被 `432 whaleguard` 拦，Skill 会用真 Edge 采集再比价；未登录时列表会跳登录页，采不到标 `needs_capture` |
| 去哪儿 | 扩展采集（**默认自动采集**，触屏 H5） | ⚠️ **需登录**（同上，Edge 登录态） | 开 | 只做目标日单点核价；`1999` 是风控不是没航班 |
| 美团 | 官方酒旅 Token 接口 | ❌ 需 `MEITUAN_HT_TOKEN` | 开 | 配置了 Token 默认参与；未配置则跳过并在报告中说明原因 |
| 航司官网（九元/首都/春秋/祥鹏） | 扩展采集（**默认不采集，可触发**，一家一个 tag） | ⚠️ **需登录**（Edge 登录态；会员价档更需账号） | 按需 | 默认跳过并在报告注明；用户确认后才触发采集；列表价可查但走你已登录的 Edge 会话 |

> **默认采集策略**：携程 / 去哪儿由 Skill 在查询前默认自动采集（Skill 用真实 Edge 扩展打开列表页、落盘后由主流程读盘比价；采集文件有效期 180 分钟）；航司官网**默认不采集**，可按需触发，且触发前会先向用户说明（有效期 90 分钟）；美团在配置了 `MEITUAN_HT_TOKEN` 时默认参与，未配置时在报告中说明跳过原因。过期或未采到的平台标 `needs_capture`，不影响其他平台出结果。
>
> **注意：携程 / 去哪儿 / 航司官网不是免登录平台。** 这三家的采集复用你 Edge 里已登录的会话（和美团要 Token 一样属于凭据前提）：先在 Edge 登录一次，登录态可复用；没登录时列表会被登录页挡住，本次采集就标 `needs_capture`，其余平台照常出结果。官网的会员价档（如九元「无行李特惠(会员)」）更需对应航司账号才能看到。

## 安装

### 前置依赖

| 依赖 | 用途 | 缺失后果 |
|---|---|---|
| Python 3.11+ | 运行 `cli.py` | 跑不起来 |
| Node.js + `npm i -g @fly-ai/flyai-cli` | 飞猪机票 | 飞猪失败，其他平台照常 |
| Microsoft Edge | 同程 / 携程 / 去哪儿 / 航司官网（只走系统 Edge，`channel=msedge`） | 浏览器类平台失败 |
| `pip install playwright` | 驱动系统 Edge 采样 | 飞猪 + 12306 不受影响（纯 HTTP） |
| 环境变量 `MEITUAN_HT_TOKEN`（可选） | 美团官方接口 | 美团记 `login_required`，不影响其他平台 |

```powershell
python -m pip install playwright
npm i -g @fly-ai/flyai-cli
flyai --version
```

> 不需要 `playwright install chromium`：只允许系统 Edge，禁用内置浏览器与自带 Chromium，违规直接抛 `BrowserPolicyError`，不静默回退。

### 放到 WorkBuddy

**方式 A：项目级（推荐）**

```powershell
# 在你的工作区根目录下
mkdir .workbuddy\skills
git clone https://github.com/<你的账号>/FareLens.git .workbuddy\skills\FareLens
```

运行数据落在 `<工作区>\tools\.ticket_history / .ticket_samples / .ticket_reports`。

**方式 B：用户级（全局可用）**

```powershell
mkdir "$env:USERPROFILE\.workbuddy\skills" -Force
git clone https://github.com/<你的账号>/FareLens.git "$env:USERPROFILE\.workbuddy\skills\FareLens"
```

运行数据统一落在 `~/WorkBuddy/ticket_lookup/tools/`，不会撒进主目录。

**方式 C：下载 ZIP**：解压后把整个文件夹放进 `<工作区>/.workbuddy/skills/`（或 `~/.workbuddy/skills/`）。

### 安装后自检

```powershell
python -m core.browser_policy
python cli.py --from 广州 --to 成都 --date 2026-12-22 --only rail12306 --no-history --no-report
```

- 第一条应打印「①只有内置浏览器 → ✅ 拒绝…②内置+Edge → ✅ 选中 Edge…」；
- 第二条能返回 12306 实时余票表，说明 Python 路径与依赖已通。

### 排障

- **携程 / 去哪儿 / 航司官网采到登录页**：先在你自己的 Edge 里登录对应平台（登录一次后可复用），再让 Skill 重新采集；不要在未登录窗口硬采，也不要用内置浏览器。
- **首次要求登录/验证（Playwright 类平台）**：把 `config.json > browser.providers.<平台>.headless` 改 `false`，跑一次 `python -m providers.<平台> --from 广州 --to 成都 --date 2026-12-22`，在弹出的 Edge 里人工过一次，之后 headless 复用 cookie（登录态在 `tools/.ticket_samples/browser_profile/<平台>/`）。
- **遇到滑块 / 点选验证**：等 5 秒，未自动放行就停手转人工，不连续重试。
- **飞猪 403**：风控，自动退避一次；仍拦只停飞猪，其余平台照常。
- **某平台失败**：单平台隔离，报告里写原因（`blocked` / `login_required` / `parse_error` / `needs_capture`）。
- **改燃油档位**：只改 `config.json > pricing.taxes`，并同步 `references/pricing.md` 变动表。

## 使用

在 WorkBuddy 对话里直接说：

- 「查广州到成都 12-20 的机票和高铁」
- 「北京到上海下周五怎么走便宜」

或敲命令行：

```powershell
python cli.py --from 广州 --to 成都 --date 2026-12-20
python cli.py --from 广州 --to 成都 --date 2026-12-20 --only fliggy,rail12306
```

常用参数：`--window N`（前后 N 天）、`--calendar-days N`（低价日历天数）、`--only 平台`、`--no-history`、`--no-report`、`--json`、`--debug`；完整列表以 `python cli.py --help` 为准。单平台调试与扩展采集命令见 [SKILL.md](SKILL.md)。

产物（相对工作区根）：

| 产物 | 位置 | 说明 |
|---|---|---|
| HTML 报告 | `tools/.ticket_reports/<出发>-<到达>__<日期>__<HHMM>.html` | 单文件自包含（内联 CSS + 内联 SVG 曲线） |
| 业务历史 | `tools/.ticket_history/<出发>-<到达>.md` | 按航线 × 出发日追加，可手改 |
| 采样记录 | `tools/.ticket_samples/<YYYY-MM-DD>/` + `<日期>_summary.md` | 每平台每次一份 JSON，30 天自动清理 |

控制台四块输出（顺序固定）：**目标日各家票价 → 价格波动（2a 日历 / 2b 历史）→ 前后三天替代 → 结论**；字段定义见 [SKILL.md](SKILL.md) 第三节。

## 示例：广州 → 杭州（2027-01-01 元旦）

一次真实运行的结果放在 [`example/`](example/)：

| 文件 | 内容 |
|---|---|
| [`example/guangzhou-hangzhou-2027-01-01.html`](example/guangzhou-hangzhou-2027-01-01.html) | 单文件 HTML 报告（六列比价 + 四块 + 内联 SVG 曲线，浏览器直接打开） |
| [`example/guangzhou-hangzhou-2027-01-01.console.md`](example/guangzhou-hangzhou-2027-01-01.console.md) | 控制台四块输出原文（含平台状态、告警与口径提示） |

**运行方式**（2026-12-27 23:26，默认参数：1 成人经济舱、前后 ±3 天、30 天低价日历）：

```bash
# 1) 先按默认流程用真实 Edge 扩展采集 携程 / 去哪儿（航司官网经用户确认后触发）
python tools/capture_write.py --provider ctrip  --from 广州 --to 杭州 --date 2027-01-01 --rows ctrip.json --prices-are bare ...
python tools/capture_write.py --provider qunar  --from 广州 --to 杭州 --date 2027-01-01 --rows qunar.json --prices-are bare ...
python tools/capture_write.py --provider airline_site --airline jd --from 广州 --to 杭州 --date 2027-01-01 --rows jd.json --prices-are bare ...

# 2) 再跑主流程，采集文件自动并入第一块
python cli.py --from 广州 --to 杭州 --date 2027-01-01
```

总耗时 19.8s，**7 个平台全部返回**：

| 平台 | 状态 | 条数 | 耗时 | 说明 |
|---|---|---:|---:|---|
| 飞猪 | 成功 | 80 | 14.6s | 体验模式（抽样非全集） |
| 12306 | 成功 | 37 | 15.7s | 余票 + 官方票价 |
| 同程 | 成功 | 96 | 14.2s | 32 个航班（页面快照） |
| 携程 | 成功 | 12 | 0.1s | Edge 扩展采集：列表页滚到底，直飞 12 班全读 |
| 去哪儿 | 成功 | 23 | 0.1s | Edge 扩展采集：触屏 H5 读到 ¥437 段（共享代码行未计入） |
| 美团 | 成功 | 6 | 19.7s | 官方 Token 接口（精选 6 条） |
| 航司官网 | 成功 | 5 | 0.1s | 九元 1 班 / 首都 4 班 / 祥鹏 4 班按航班号取低；春秋当日「已售完」无运价 |

**结果摘要**

- **第一块（目标日）**：24 个去重航班、20 条火车票记录（机票六列并排：飞猪 / 同程 / 携程 / 去哪儿 / 美团 / 航司官网）。机票最低到手价 **¥370**——九元航空 AQ1071（白云 18:55 → 萧山 21:00，2h05；美团展示价 ¥170 + 机建燃油 ¥200）；火车最低 **D56 ¥217**（二等座，广州白云 20:30 → 杭州南 09:49+1，13h19）。
- **第二块（波动）**：2a 低价日历 64 天有价（抽样），目标日日历价 ¥410、01-02 同为 ¥410；**目标日以第一块单日精确查 ¥370 为准**。2b 历史已有一条 22:27 的记录（¥370），可供后续对比。
- **第三块（前后三天）**：12-29 ¥400 / 12-30 ¥400 / 12-31 ¥440 / **01-01 ¥370** / 01-02 ¥410 / 01-03 ¥750 / 01-04 ¥470 ——目标日处于三天窗口低位。
- **第四块（结论）**：
  - 推荐 **AQ1071**（18:55→21:00，¥370，门到门约 245 分钟）；
  - 为什么不是最便宜那班：比最便宜的 **D56**（¥217，在途 13h19）贵 ¥153，但门到门少 594 分钟（9h54）；
  - 最省钱 D56 ¥217；最快 3U6202 ¥538（门到门约 225 分钟）；
  - 改期建议：目标日已是前后三天低位；中转 ¥850 不比直飞 ¥370 便宜，不推荐绕行。
- **多源价差**：AQ1071 六源 ¥370–409（美团最低、携程最高，差 10.5%）；JD5269 官网 ¥485 最低（首都官网裸价 ¥285，祥鹏同班卖 ¥410）；GJ8996 / GJ8860 同程 ¥650 明显高于其他源（价差 40%+，已标 ⚠）。

> 价格为 2026-12-27 23:26 的查询快照，最终以各平台结算页为准。本次运行还在工作区 `tools/` 生成了报告、业务历史与 7 份采样记录（`.gitignore` 已排除，不随仓库分发）。

## 工作流程

```
用户输入（出发地 / 目的地 / 日期）
        │
        ▼
Agent 预采集：携程 / 去哪儿（默认，无未过期采集时）；航司官网仅按需且先说明
        │
        ▼
cli.py  解析输入（默认广州、1 成人、经济舱；相对日期回述确认）
        │
        ▼
providers/registry.py  并发调度各平台 Provider（ThreadPoolExecutor）
        │  ├─ fliggy       → flyai CLI 子进程
        │  ├─ rail12306    → HTTP 直连（暖 Cookie + 站点码缓存）
        │  ├─ tongcheng    → Playwright + 系统 Edge 采样
        │  ├─ ctrip / qunar / airline_site → 读扩展采集 capture（过期判 needs_capture）
        │  └─ meituan      → 官方 Token 端点
        │  每个 Provider 返回统一的 Offer / ProviderResult；失败只影响自己
        ▼
core/normalize.py → core/taxes.py → core/score.py
  字段归一 → 逐段机建燃油估算 → 到手价 + 门到门综合排序
        │
        ▼
cli.py build_model()  装配四块输出
        │
        ├─ core/history.py     业务历史 Markdown（航线 × 出发日）
        ├─ core/sampler.py     采样记录 JSON + 每日 summary + 过期清理
        └─ core/report_html.py 单文件 HTML 报告（内联 SVG 曲线）
```

关键设计：

- **一平台一文件**：平台 URL、选择器、映射、风控特征都在 `providers/<平台>.py`；主流程零平台知识。
- **异常不外溢**：`Provider.safe_fetch()` 兜底，异常转 `status`；连续失败 3 次自动跳过本次。
- **数值单一来源**：税费档位、阈值、开关都在 `config.json`，文档不再复述具体数值。

## 目录结构

```
FareLens/（仓库根）
├── README.md                # 本文件：定位、安装、使用、架构
├── SKILL.md                 # Agent 执行规则（触发、四块、降级铁律）
├── config.json              # 平台开关、路径、排序参数、税费档位
├── cli.py                   # 解析 → 调度 → 四块 → 历史 → 报告
├── example/                 # 真实运行样例（HTML 报告 + 控制台原文）
├── references/              # 平台实测、口径、采样规范、调研归档
├── providers/               # 一平台一文件 + registry + base 契约
├── core/                    # 配置、归一、估值、税费、历史、采样、报告
├── tools/capture_write.py   # 扩展采集落盘校验工具
└── assets/report.css        # HTML 报告样式
```

## 扩展一个新平台

1. 在 `providers/` 新建 `<name>.py`，继承 `providers.base.Provider`，实现 `fetch(q)` 返回 `ProviderResult`（内部转成 `Offer`）。
2. 在 `providers/registry.py > _load_all()` 注册一行。
3. 在 `config.json > providers.<name>` 加开关。

不改 `cli.py`，不改报告模板。

## 注意事项

- 仅用于个人查询与学习研究，不提供下单/支付/占座/抢票能力，不存储平台账号密码。
- 平台页面与接口随时可能改版或下线；项目如实标记失败原因，不编造价格；结算价以官方 App / 网站为准。

## License

使用前请补充 License 文件（例如 MIT）；未附带时默认保留所有权利。
