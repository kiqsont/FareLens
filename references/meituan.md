# 美团机票专项

> 结论（2026-12-11 复验）：**网页侧无入口；官方酒旅 Token 接口可用，已接入并默认开启。**
> 单次约 14s 回 6 条「精选」（航班号/时刻/机场/展示价/可下单 dpurl 短链），只有 6 条 → 只做补充列，不替代全量列表。

## 一、入口实测

| 入口 | 结果 | 判断 |
|---|---|---|
| `www.meituan.com/flight/` | 301 → `www.meituan.com` | PC 入口已下线 |
| `i.meituan.com/flight/` | 303 → `i.meituan.com/mttouch/page/home` | 触屏入口已下线 |
| `flight.meituan.com` | 连接失败 | 域名不存在 |
| `POST .../v1/api/voyage/openapi/query`（无令牌） | 401「鉴权失败，缺少或无效的访问令牌」 | 接口在，要令牌 |
| 同上（带 `Authorization: <token>`） | 200 `{"result":"SUCCESS","data":"<markdown>","code":0}` | 可用 |

机票只在 App / 小程序里，浏览器抓包不成立——不是风控，是入口不存在。

## 二、可用通道

| 通道 | 入口 | 要 Key | 能比价吗 |
|---|---|---|---|
| **官方酒旅 Skills（已接）** | `POST https://mcp-open-cater.meituan.com/v1/api/voyage/openapi/query` | 要 Token（`developer.meituan.com`），最多 5 个 | 能（税前价 + 税费估算） |
| 开放平台 AI Hub MCP | `developer.meituan.com/ai-hub` | 同后端 Token | 同上 |
| 第三方 `mcp-meituan-travel` | 代理转发 | 来源不可溯源 | 不建议 |
| 企业版 / 分销平台 | 需企业资质签约 | — | 不能（全价/底价不是售价） |

- 本 skill **直接打官方端点**（标准库，不装 Node）；`backend=ht_ai_cli` 走 `npx @meituan-travel/ht-ai` 仅作对照
- 官方 CLI 会把 401 映射成 `E_API_ERROR`，采样分不清「没 Token」和「参数错」；直连端点可区分
- 历史调研（GitHub 仓库评审）见 `archive.md`

## 三、返回与价格口径

真实返回（2026-12-11，广州→成都 2026-12-20）：

```
[海航｜首都航空JD5161 广州·白云→成都·天府 2026-12-20 07:50→10:05 2h15m 经济舱 ¥328](http://dpurl.cn/xxxx)
[中国国航CA4327 广州·白云→成都·双流 2026-12-20 08:00→10:40 2h40m 经济舱 ¥404](http://dpurl.cn/xxxx)
...
🔍 小贴士：点击查看[其他符合要求的航班](http://dpurl.cn/xxxx)
```

- 一次 6 条按早/中/晚分组的「精选」；带 `dpurl.cn` 短链（写入 `Offer.deep_link`）
- 价格实测为完整数字；代码仍保留脱敏行（`¥5XX`）剔除逻辑
- 解析只认「航班号 + 两个时刻 + 一个完整 ¥数字」齐备的行，缺一个就丢弃并计数
- **口径 `prices_are=bare_inferred`（税前推定）**：JD5161 展示 ¥328，若含税则裸价只剩 128，低于单段燃油 150 不可能；且低于同程裸价起价 ¥360 → 判税前，到手价 = 展示价 + 机建燃油
- 改含税口径：`config.json > providers.meituan.prices_are = "gross"`；`evaluate_only=true` 时只作参考列、不进综合排序

## 四、配置与调用

配置全部在 `config.json > providers.meituan`（`enabled` / `backend` / `prices_are` / `evaluate_only` / `timeout_s` / `channel` / `token_env`）；Token 只读环境变量 `MEITUAN_HT_TOKEN` 或 `~/.config/meituan-travel/config.json` 的 `key`，不落盘。

```bash
python -m providers.meituan --from 广州 --to 成都 --date 2026-12-20          # 约 14s，6 条；无 Token → login_required
python -m providers.meituan --from 广州 --to 成都 --date 2026-12-20 --raw    # 只看原文
python cli.py --from 广州 --to 成都 --date 2026-12-20                       # 第一块自动并入美团列
```

实测对账：JD5161 飞猪 ¥560 / 同程 ¥560 / **美团 ¥528**；CA4310 飞猪 ¥650 / 同程 ¥670 / **美团 ¥599**——量级与「裸价 + 200 税」自洽。

## 五、边界与风险

1. **只有 6 条**：官方按「高性价比」挑，标「精选非全集」，不能单靠它判「当天没更便宜的」
2. **价格未与结算页对账**：`price_verified=false` 保留，展示价可能是会员价/券后价
3. **单次 14s 起**：只在目标日调用，不进窗口扫描
4. **Token 安全**：只放环境变量或官方 CLI 配置文件；泄露后去控制台删除重建（最多 5 个）
5. **口径可翻转**：若美团改为含税展示，把 `prices_are` 改 `gross` 即可，不用改代码

## 六、复验清单

```bash
curl -s -o /dev/null -w "%{http_code} -> %{redirect_url}\n" https://www.meituan.com/flight/
curl -s -X POST https://mcp-open-cater.meituan.com/v1/api/voyage/openapi/query \
  -H "Authorization: $MEITUAN_HT_TOKEN" -H "Content-Type: application/json" \
  -d '{"city":"广州","query":"广州到成都 2026-12-20 的机票","originQuery":"查机票","channel":"meituan-developer"}' \
  -w "\nHTTP=%{http_code}\n"
python -m providers.meituan --from 广州 --to 成都 --date 2026-12-20
```

判读：`HTTP 200 + result=SUCCESS` 正常；`401` = Token 失效（不是「无航班」）；`www.meituan.com/flight/` 若某天回 200，说明网页入口复活，可重开浏览器路径。
