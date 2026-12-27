# 去哪儿（Qunar）专项

> 一句话：PC 老入口已死，移动触屏入口活着，但接口有 `Bella` 签名墙；
> 只走**扩展采集**（**默认自动采集**：查询前无有效采集时由 Agent 先采），只能做**目标日单点核价**（全局约 5 分钟/次限流）。
> 历史调研（GitHub 清单、JiPiao 方案 B、市面工具）见 `archive.md`。

## 一、入口与接口事实（2026-12-11）

| 路径 | 结果 |
|---|---|
| `flight.qunar.com/site/oneway_list.htm`（PC 老入口） | 302 → 首页，已死 |
| `touch.qunar.com/ncs/page/flightlist?depCity=广州&arrCity=成都&goDate=YYYY-MM-DD...` | **200**，页面带 `window.nShirley` / `piccoloT` / `june_v` / `Bella` |
| `POST touch.qunar.com/flight/api/touchInnerList` | 不带 `Bella` → 200 但 `bstatus.code=1999` |
| `flight.qunar.com/touch/api/domestic/wbdflightlist` | 200 但 `flights` 恒空（软拦截，别用） |

- 真 Edge 打开时 `touch.qunar.com` 会 302 到登录页；**实际入口用 `m.flight.qunar.com/h5/flight/`**（需登录态：用已登录的 Edge 会话可开，填表后落到 `m.flight.qunar.com/ncs/page/flightlist?...`）
- 城市参数用**中文名**；必须移动 UA / 窄视口（`config.json > browser.providers.qunar.mobile=true`）
- `1999` 是**风控/限流码，不是「没航班」**（报错文案本身会骗人）→ 标 `blocked`
- 接口约 **5 分钟/次（全局，与航线无关）** → 不做 2a 日历、不进前后三天窗口

## 二、价格口径（已对账 = 裸价）

- 详情页明写「**以下价格不含机建燃油**」→ `prices_are=bare`
- 互证：JD5161 列表 ¥360 + 税 ¥200 = **¥560**，与飞猪 ¥560 / 同程 ¥560 一致
- 详情页列全部供应商运价（实测 ¥360/¥390/¥470/¥500/¥510/¥530/全价¥2070），最便宜档标「无免费托运、退改234元起」→ 可在 rows 里带 `refund` / `baggage`
- 若某天列表改为含税，采集时显式写 `--prices-are gross`

## 三、操作手册

1. Agent 用真 Edge（扩展驱动，移动视口）打开 `https://m.flight.qunar.com/h5/flight/`，选广州→成都→目标日，进入列表
2. 读列表行（航班号可空；按「航司 + 起飞时刻」匹配到同航班），写成 `rows.json`
3. 落盘（`prices_are` 必填）：

```bash
python tools/capture_write.py --provider qunar --from 广州 --to 成都 --date 2026-12-20 \
    --rows rows.json --prices-are bare \
    --page-url "https://m.flight.qunar.com/ncs/page/flightlist?..." \
    --complete false --note "只读首屏 12 行"
```

4. 正常跑 `python cli.py --from 广州 --to 成都 --date 2026-12-20`，去哪儿自动并入第一块

## 四、采集规则与坑

- **无票行必须剔除**：`seats_left` 写 `"无"`/`"售罄"`/`0` → provider 用 `nz.seats_available()` 判 False，不进比价并报「剔除 N 条」（列表「¥300起」可能是已售罄政策）；`*` = 未开售，属未知，**不能当售罄**
- 缺航班号的行按「航司+起飞时刻」匹配，匹配不上只在 warnings 点名，不出错价
- 无采集文件 → `status=needs_capture`（detail：签名墙挡脚本），不报错、不降级
- `coverage.complete=false` → 报告标「采集不完整」，不假装全集
- 桌面视口一屏只显示约 8 行，滚动用列表内拖拽或点「顶部」；H5 按 430px 手机宽设计
- 列表会自己变（同一航班两次刷新报价可差 ¥50），排序是「推荐」不是价格序；顶部日历条的最低价值得用来做完整性校验

## 五、能力边界

- **网页通道拿不到历史价格**：列表 / 详情 / 日历都只有「此刻」报价；顶部 5 天价格是「不同出发日」的当前报价，**不是历史**，别混进 2b
- 去哪儿 App 有「历史价格走势」（近 7 天），但不对网页端暴露；要接只能抓 App 请求
- **网页价 ≠ App 价**（页面自己声明「不同端展示机票产品不同」）：同一班 8L9976 曾出现 App ¥269 / 网页 ¥360 → 报告是网页价，结论别承诺「全网最低」
- 所以 2b 对去哪儿只能**自采积累**：每天跑一次落一份，连续 7 天才有曲线

## 六、复验清单

```bash
# ① 页面活不活（移动 UA）
curl -s -o /dev/null -w "%{http_code} %{size_download}\n" \
  -A "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148" \
  "https://touch.qunar.com/ncs/page/flightlist?depCity=%E5%B9%BF%E5%B7%9E&arrCity=%E6%88%90%E9%83%BD&goDate=2026-12-20&from=touch_index_search&child=0&baby=0&cabinType=0"
# 期望 200 + 60w 字节级；若 302 → 入口又变了，重测

# ② 接口还在不在（不带 token 应回 1999，不是 404）
curl -s -X POST "https://touch.qunar.com/flight/api/touchInnerList" \
  -H "Content-Type: application/json" -H "Referer: https://touch.qunar.com/ncs/page/flightlist" \
  -d '{"depCity":"广州","arrCity":"成都","goDate":"2026-12-20","firstRequest":true}' | head -c 200
```
