# FareLens · 出行票务比价 Skill

一个给 AI Agent / 命令行用的「机票 + 火车票」多平台比价技能：说一句话（**出发地 + 目的地 + 日期**），并发查飞猪、12306、同程、携程、去哪儿、美团、航司官网，输出固定四块结果（目标日各家票价 / 价格波动 / 前后三天替代 / 结论），并生成可追溯的业务历史与单文件 HTML 报告。

> **只查询，不下单 / 不支付 / 不占座 / 不抢票；不存账号密码。** 价格一律按「裸价 + 机建燃油 = 到手价」口径比对。

## 它解决什么

- **口径统一**：各平台统一换算成「到手价」再排序，避免「列表 360、结算 600」。
- **多源并发 + 单平台隔离**：一家失败、被风控或要登录，只停这一家，报告写明原因。
- **不编造**：没查到的写「未接入 / 未开售 / 被风控 / 需采集」，不用日历价冒充航班明细。
- **可解释的推荐**：综合排序 = 到手价 + 门到门耗时 × 时间价值（默认 1 元/分钟，可在 `config.json` 调整）。

## 平台支持

| 平台 | 采集方式 | 免登录 | 默认 | 备注 |
|---|---|---|---|---|
| 飞猪 | `flyai` CLI（`npm i -g @fly-ai/flyai-cli`） | ✅ 体验模式免 Key | 开 | 主力源，价格为券后裸价，需补税费 |
| 12306 | 纯 HTTP 直连 | ✅ | 开 | 余票 + 官方票价权威源；超 15 天预售期报「未开售」 |
| 同程 | Playwright 驱动系统 Edge | ✅ | 开 | 航班列表 + 全月低价日历 |
| 携程 | 扩展采集落盘 + 读盘 | ✅ 真 Edge 免登 | 开 | 脚本层被 `432 whaleguard` 拦，需真浏览器采集 |
| 去哪儿 | 扩展采集落盘（触屏 H5） | ✅ | 开 | 只做目标日单点核价；`1999` 是风控不是没航班 |
| 美团 | 官方酒旅 Token 接口 | ❌ 需 `MEITUAN_HT_TOKEN` | 开 | 无 Token 记 `login_required`，不影响其他平台 |
| 航司官网（九元/首都/春秋/祥鹏） | 扩展采集落盘（一家一个 tag） | ✅ | 开 | 官网采集，价格口径按采集声明 |

> 携程 / 去哪儿 / 航司官网由 Agent 用 Edge 扩展采集后落盘，再由主流程读盘比价（采集文件有效期 180 分钟，航司官网 90 分钟，过期不参与比价）。没有扩展环境时这三类显示 `needs_capture`，飞猪 + 12306 + 同程仍可出结果。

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

- **首次要求登录/验证**：把 `config.json > browser.providers.<平台>.headless` 改 `false`，跑一次 `python -m providers.<平台> --from 广州 --to 成都 --date 2026-12-22`，在弹出的 Edge 里人工过一次，之后 headless 复用 cookie（登录态在 `tools/.ticket_samples/browser_profile/<平台>/`）。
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

## 工作流程

```
用户输入（出发地 / 目的地 / 日期）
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
