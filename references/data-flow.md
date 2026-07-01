# 数据链路与排错

## 端到端链路

```text
用户请求
  -> SKILL.md 判断复盘口径
  -> scripts/smoke_mootdx_stockstats.py 验证本地数据环境
  -> scripts/generate_a_stock_review.py 拉取行情/情绪/板块/个股数据
  -> collect_snapshot() 聚合结构化 JSON
  -> data/snapshots/a_stock_review_YYYYMMDD.json 保存可回放快照
  -> render_daily_markdown() 生成 Markdown
  -> render_daily_report() 生成 HTML
  -> render_weekly_report() 生成周度 HTML
```

## 关键模块

- `MarketClient.get_json()`：统一 HTTP 请求、重试、记录访问问题。
- `create_tdx_client()`：探测内置 TDX TCP 服务器并创建 mootdx client。
- `eastmoney_trends()`：取指数、行业、题材板块的日内分时和 3 日路径。
- `limit_pools()`：取东财涨停池、炸板池、跌停池、昨日涨停池。
- `sohu_market_breadth_history()`：取连续上涨家数和涨停家数历史。
- `choose_review_stocks()`：选择容量票、异动票、趋势回溯样本和失败对比样本。
- `stock_traceback_rows()`：生成个股逐日回溯。
- `stock_failure_compare_rows()`：生成成功票与失败票对比。

## 常见失败

| 现象 | 优先检查 | 处理 |
|---|---|---|
| mootdx 连接失败 | TCP 7709、网络、防火墙 | 跑 smoke 脚本，更新 `TDX_SERVERS` |
| stockstats 报错 | pandas/stockstats 版本、K 线字段 | 确认包含 open/high/low/close/volume |
| 东财接口空数据 | 访问频率、网络风控、Referer | 降频、换网络，保留 access issue |
| 板块领涨显示代码 | 东财字段 f128/f140 混用 | 表格只展示 `leader` 名称 |
| 3 日路径有小数 | 渲染层未整数化 | 检查 `three_day_trend_summary()` |
| MD 缺个股模块 | 渲染层未接入 `review_stocks` | 检查 `render_daily_markdown()` |

## 验证命令

```bash
python3 -m py_compile scripts/generate_a_stock_review.py
.venv/bin/python scripts/smoke_mootdx_stockstats.py
.venv/bin/python scripts/generate_a_stock_review.py --trade-date 2026-07-01
rg -n "个股样本|逐日回溯|同板块失败票对比" reports/
```
