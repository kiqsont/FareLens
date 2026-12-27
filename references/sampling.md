# 采样记录规范与用法

> 采样记录不是日志，是**维护线索**：某平台忽然不准了，看一眼就知道是改版、登录墙还是选择器失效。

## 一、落盘规则

**每平台每次采样结束必落一份**（`core/sampler.py`，由 `Provider.safe_fetch()` 自动调用）：

```
tools/.ticket_samples/
├── 2026-12-10/
│   ├── fliggy__CAN-CTU__2026-12-20__1237.json
│   ├── rail12306__CAN-CTU__2026-12-20__1237.json
│   └── ...
├── 2026-12-10_summary.md      ← 当日汇总：平台/状态/条数/耗时/原因
├── raw/                       ← 原始响应、截图（>200KB 截断单独存）
└── .fail_state.json           ← 连续失败计数（供自动降级）
```

- 文件名：`<provider>__<出发IATA>-<到达IATA>__<出发日>__<HHMM>.json`
- 保留：JSON 30 天（`sampling.keep_days`），`summary.md` 长期保留，`raw/` 超 200KB 截断
- 采集文件：`tools/.ticket_samples/extension/<provider>__<FROM>-<TO>__<date>__<HHMM>[__tag].json`（TTL 见 `config.json > capture`）

## 二、单份字段

```json
{
  "run_id": "2026-12-10T12:37:26",
  "provider": "fliggy", "label": "飞猪", "kind": "flight",
  "query": {"from": "广州", "to": "成都", "date": "2026-12-20",
            "adults": 1, "cabin": "economy", "window": 3, "calendar_days": 30},
  "status": "ok",                  // ok|empty|login_required|blocked|parse_error|timeout|error|disabled|needs_capture
  "status_detail": "",
  "elapsed_ms": 9200,
  "invocation": {"type": "cli", "cmd": "flyai search-flight", "args": {...}},
  "parsed": {"offers": 82, "by_kind": {"flight": 68, "calendar": 14},
             "dates": ["2026-12-17", "..."], "fields_missing": ["baggage", "refund"]},
  "raw_ref": "", "screenshot_ref": "",
  "error": "", "warnings": ["飞猪体验模式：部分结果可能受限"],
  "env": {"headless": null, "logged_in": true}
}
```

浏览器 / 扩展采集额外关注：`invocation.final_url` 与 `tried[]`（哪一步、HTTP 几、落到哪）、`raw_ref`（现场 HTML/截图）、`env.engine`（必须是 `Edge`，出现 `Chromium(bundled)` 则该轮不可信）、`env.logged_in`。

## 三、怎么用它优化采样

| 现象 | 看哪个字段 | 判断 | 动作 |
|---|---|---|---|
| 忽然 0 条但请求 200 | `status_detail` + `raw_ref` | 改版 / 字段改名 | 改 `providers/<平台>.py` 映射 |
| `blocked` / `login_required` | `status_detail` + `screenshot_ref` | 登录墙 / 风控 | 走人工登录，不是改代码 |
| `fields_missing: ["price"]` | `parsed.fields_missing` | 解析漏字段 | 补映射 |
| `elapsed_ms` 一路涨 | `summary.md` 耗时列 | 平台变慢/开始超时 | 调 `timeout_s` 或降并发 |
| 连续 3 次 `parse_error` | `.fail_state.json` | 该平台该修了 | 自动降级已生效，人工修 |
| 日历价明显失真 | `parsed.by_kind.calendar` + `parsed.dates` | 抽样覆盖不足 | 换源或缩短日历窗口 |

**看趋势不看单次**：单次超时是抖动，连续三次才是坏了（所以有 `.fail_state.json`）。

## 四、与业务历史的边界（别混）

| | 业务历史 | 采样记录 |
|---|---|---|
| 目录 | `tools/.ticket_history/` | `tools/.ticket_samples/` |
| 维度 | 航线 × 出发日 | 平台 × 每次调用 |
| 谁读 | 用户 | 维护者 |
| 能不能改 | **能，手改随意** | 别改，机器读 |
| 保留 | 永久 | 30 天 |

用户改业务历史时不要覆盖：每次查询**追加**一条，历史文件永不被程序重写。

## 五、每日汇总示例

| 时间 | 平台 | 状态 | 条数 | 耗时 | 说明 |
|---|---|---|---|---|---|
| 12:37:08 | 12306 rail12306 | ok | 26 | 4.6s | 剔除 1 条时刻占位行 |
| 12:37:26 | 飞猪 fliggy | ok | 82 | 9.2s | 体验模式抽样 |

这张表就是采集健康度：一眼看出谁在工作、谁躺了、谁在装死。
