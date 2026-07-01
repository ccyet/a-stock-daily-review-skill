# A Stock Daily Review Skill

面向 qclaw / Codex / Claude Code 的 A 股盘后复盘 skill。它把 `a-stock-data` 的行情、涨跌停、板块、分时和技术指标能力封装成可复用的日度/周度复盘流程，并输出 Markdown、HTML 和可回放 JSON 快照。

## 能力

- 重点指数：上证指数、深证成指、创业板指、科创50、A 股平均股价。
- 市场情绪：涨停、炸板、跌停、连板梯队、连续 5 日涨停和上涨家数变化。
- 板块结构：行业/题材强度、领涨股、日内分时、连续 3 日小趋势。
- 个股样本：主线容量票、异动观察票、MA5 状态、5 日表现、分时承接。
- 趋势回溯：强趋势股最近 5-8 日逐日回溯，并和同板块失败票对比。

## 安装

```bash
git clone https://github.com/ccyet/a-stock-daily-review-skill.git
cd a-stock-daily-review-skill
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## 运行

```bash
.venv/bin/python scripts/smoke_mootdx_stockstats.py
.venv/bin/python scripts/generate_a_stock_review.py --trade-date 2026-07-01
```

输出位置：

- `reports/daily-review-YYYYMMDD.md`
- `reports/daily-review-YYYYMMDD.html`
- `reports/weekly-review-YYYYMMDD.html`
- `data/snapshots/a_stock_review_YYYYMMDD.json`
- `designs/a-stock-data-guide/index.html`

本地预览：

```bash
python3 -m http.server 4311
```

打开 `http://localhost:4311/reports/daily-review-YYYYMMDD.html`。

## qclaw 使用

把本仓库作为一个 qclaw skill 目录使用，根目录的 `SKILL.md` 是入口。也可以复制到：

```bash
~/.qclaw/skills/a-stock-daily-review/
```

触发示例：

```text
使用 a-stock-daily-review skill，跑今天 A 股日度复盘，输出 md 和 html。
```

## 数据来源

本项目使用 `a-stock-data` 的数据组织思路，并在脚本里直接实现必要端点：

- mootdx：日 K、分钟 K、技术指标基础数据。
- stockstats：MACD、RSI 等指标。
- 腾讯财经：指数和部分 K 线 fallback。
- 东方财富：指数/板块分时、行业/概念、涨跌停池。
- 搜狐市场总貌：连续上涨家数。
- 同花顺：涨停原因与热榜辅助。

上游项目：<https://github.com/simonlin1212/a-stock-data>

## 排错

先跑：

```bash
.venv/bin/python scripts/smoke_mootdx_stockstats.py
```

再看快照里的：

- `data_environment`
- `access_issues`

如果 `mootdx` 失败，优先检查 TCP 7709 是否可达；如果东财端点失败，先降频重试或换网络，不要把失败静默伪装成完整复盘。

## 说明

报告用于复盘和研究，不构成投资建议。

## License

Apache-2.0
