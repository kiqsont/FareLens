# 航司官网采样流程（九元 / 首都 / 春秋 / 祥鹏）

> **默认不采集**：仅当用户明确要求或确有必要、且已先向用户说明后再触发采集（报告会注明「默认不采集，可触发」）。
> 官网搜索接口挂在浏览器指纹后面，且要用**已登录的 Edge 会话**（不是免登录），**只能用扩展驱动真 Edge 采**，采完落盘（`tools/.ticket_samples/extension/`）。
> 采集结果由 `providers/airline_site.py` 读盘比价，一家一个 tag，互不覆盖。

## 一、开工前

- 浏览器：WorkBuddy 扩展控制的 Edge（`browsers_list` 里 `type: "extension"`），不用内置浏览器或脚本驱动的浏览器
- 一次只采**一个航线 + 一个目标日**；多数官网的价格会话 1~2 分钟就过期
- 看启用了哪几家：`python -m providers.airline_site --list`

## 二、通用流程

1. **打开官网首页**，有公告弹窗先点 `知道了` / `确 定`（航班公告、cookie 提示）
2. **填出发/到达城市**：点输入框 → 输入汉字 → `ArrowDown` + `Enter` 选第一项（坐标点联想项会被面板吞掉）
3. **选日期**：点日期框 → 日历里点目标日；坐标点不开时改用 DOM 节点点击（`input[placeholder=出发日期]`）
4. **点查询 / 开始预订** → 等列表渲染（3~8 秒）
5. **读行**：`起飞→降落 / 机场+航站楼 / 时长 / 航班号+机型 / 舱位价`；顶部日期条给整段日期最低价
6. 立刻落盘（见第五节），别等下一家

> **遇到滑块 / 点选验证**：**先等 5 秒**（有时会自动放行）；5 秒没过立刻**停手转人工**（告知在哪个标签页点什么/拖什么），人工过完再读行落盘。禁止连续重试（会锁更久），禁止自行解验证。

## 三、逐家要点

| tag | 航司 | 入口 | 首访弹窗 | 状态（2026-12-12 复核） |
|---|---|---|---|---|
| `9air` | 九元 | `www.9air.com/zh-CN/book/booking`（首页 `/zh-CN/` 更稳） | **连弹两个**「温馨提示」 | ✅ 全流程 + 12-20 实采（AQ1115 ¥479） |
| `jd` | 首都 | `www.jdair.net` | 「温馨提示」长公告 + cookie 条 | ✅ 12-20 实采 4 班 |
| `9c` | 春秋 | `www.ch.com` | 会员券弹窗（关一次会换位再弹） | ✅ 实采：本航线当日**已售完**（无运价，不是采集失败） |
| `8l` | 祥鹏 | `www.luckyair.net` | 两个「温馨提示」 | ✅ 12-20 实采直飞 4 班；首次查询可能弹验证，按上节规则处理 |

**九元**：直达 `book/booking` 偶发卡全屏 loading → 改走首页 `/zh-CN/` 查；日期框 `readonly` 只能点日历；点查询后**必弹**「温馨提示」，关掉才看得到列表；URL 不认参数，只能在 UI 填。实测 12-20 仅 1 班：`AQ1115 12:35→14:55 ¥479`（全价 ¥1890）。

**首都 / 祥鹏**：海航系同一套前端、共享库存；结果页**支持 URL 直达**（比填表稳，少一次风控）：

```
https://www.jdair.net/micro/main/flight/search?type=ONEWAY&isInternational=false&ADT=1
   &depCode=CAN&arrCode=CTU&depType=city&arrType=city&depDate=2026-12-20
https://www.luckyair.net/micro/main/flight/search?     （同上参数）
```

- 12-20 实测 4 班：`JD5161 07:50→10:05 ¥342`、`HU7151 09:55→12:15 ¥560`、`HU7251 14:20→16:45 ¥490`、`HU7351 15:55→18:15 ¥730`
- 两家同卖同一航班、价格不同：`JD5161` 首都 ¥342 / 祥鹏 ¥470 → 按航班号聚合取低（¥542）
- 祥鹏另有 3 条 21:15 起飞的 8L **联程**（¥620/¥930/¥930）→ 中转，**不要记成直飞**
- 只抄经济舱；页面同时出现公务舱时不要写进 rows

**春秋**：会员券弹窗关两次；结果页纯 URL 直达 `https://flights.ch.com/CAN-CTU.html?FDate=2026-12-20&SType=0&MType=0`；实测当日「已售完」、前后日期全 `--`。

## 四、价格口径

| 航司 | `prices_are` | 依据 |
|---|---|---|
| 九元 | `bare` | ¥479 为票价；同程到手 ¥669 → +200 后自洽 |
| 首都 / 祥鹏 | `bare`（已互证） | HU7251 ¥490 + 200 = 690，与 OTA 到手一致；祥鹏同班同价 |
| 春秋 | `gross`（待有价数据核对） | 促销页脚注写明票价已含民航发展基金/燃油附加费 → 别再加 200；本次无运价未实价验证 |

到手价 = 展示价 + 机建 50 + 燃油 150（>800km）；`core/taxes.py` 按航段距离算。
页面上的「经济舱全价 2070」只是折扣基准，**不要当售价**。

## 五、落盘与复验

```bash
python tools/capture_write.py --provider airline_site --airline jd \
    --from 广州 --to 成都 --date 2026-12-20 \
    --rows rows.json --prices-are bare --page-url "https://www.jdair.net/" \
    --complete true --note "列表首屏全量"

python -m providers.airline_site --from 广州 --to 成都 --date 2026-12-20        # 读盘；无采集回 needs_capture
python -m providers.airline_site --url --airline jd --from 广州 --to 成都 --date 2026-12-20  # 出采集页 URL
```

`rows.json` 每条至少 `code / carrier / dep / arr / price`，可选 `dep_point / arr_point / seat_class / baggage / refund / aircraft`。

## 六、坑与边界

| 坑 | 表现 | 处理 |
|---|---|---|
| 坐标点城市联想 | 点下去变成打开城市面板 | 用 `ArrowDown` + `Enter`，或 DOM 节点点击 |
| URL 参数无效（仅九元） | 九元 PC 站忽略 `?departure=&arrival=&date=` | 只能在 UI 填；首/祥/春可直接用 URL |
| 官网卖别家航班 | 首都站出现海航 HU 航班 | 按航班号归属，别记成官网品牌 |
| 价格会话过期 | 九元停顿约 1 分钟弹「请重新选择航班」 | 重查；**采到立刻落盘**，TTL 90 分钟 |
| 采集过期 / 缺失 | 超 `capture_ttl_min`（90 分钟） | 不参与比价，标 `needs_capture`；warning 逐家说明 |
| 别直连接口 | `/shop/api/*`、`searchFlight` 直连恒 500 | 只有真浏览器会话能过 |

- `coverage` 按实际写：只读首屏就 `complete=false` 并在 `note` 说明
- 官网走**已登录的 Edge 会话**查价（不是免登录；会员价档更需航司账号），另卡浏览器指纹；`requires_login=false` 只表示工具不向你索要账号密码，登录由你自己在 Edge 完成
