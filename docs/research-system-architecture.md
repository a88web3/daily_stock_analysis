# DSA 投研系统架构与模块边界

> 本文描述本 fork 作为「本地 AI 驱动的美股 / 港股 / ETF 智能投研系统」部署时的
> 模块功能边界、数据来源与降级路径。代码级 fork 差异清单见
> [MODIFYINGS.md](../MODIFYINGS.md)，归属见 [NOTICE.md](../NOTICE.md)。

## 0. 一图总览

```
 Futu OpenD ──┐                              ┌─→ Studio MLX Qwen (本地,主)
 (持仓/自选)   │                              │
              ├─→ main.py 调度 → pipeline ─→─┼─→ 百炼 qwen auto (云,降级1)
 NewsNow/RSS ─┘        │                      └─→ DeepSeek 官方   (云,降级2)
 (资讯池)               │
                        ├─→ 决策信号落库 → 回测评估 → 胜率统计 (闭环)
                        ├─→ 组合模块: 富途镜像/手工/CSV → 快照 → 风险分析
                        └─→ 报告渲染 → Telegram / 企业微信 推送
```

## 1. 推理层（本地优先 + 可配置降级）

**边界**：只负责"prompt 进、结构化 JSON 出"，不含行情与业务逻辑。

| 顺位 | 渠道 | 来源 | 实测性能 |
|---|---|---|---|
| 主 | `localstudio`：`openai/mlx-community/Qwen3.6-27B-OptiQ-4bit` | Mac Studio (M5 Max/64G) `http://studio.local:8000/v1`，MLX 4bit 量化 | prefill ~75 tok/s，decode ~11 tok/s；单股 60–270s |
| 降级1 | `dashscope`：`openai/auto`（百炼 Token Plan，平台自动路由 qwen 系） | `token-plan.cn-beijing.maas.aliyuncs.com` | 单股 ~66s |
| 降级2 | `deepseek/deepseek-flash` | api.deepseek.com | 兜底 |

- 路由机制：`LITELLM_MODEL`（主）+ `LITELLM_FALLBACK_MODELS`（逗号分隔依次尝试）；
  任一模型**异常或超时即落入下一环**（`src/analyzer.py` 降级循环）。
- 关键 fork：`LLM_REQUEST_TIMEOUT_SECONDS=360` 注入单次请求墙钟上限（未配置=上游
  不限时行为）。没有它，本地"慢但不挂"的请求会拖满单股预算被整体取消而非降级。
- 配置位置：`.env`（运行时），模板见 `.env.example`，指南见 `LLM_CONFIG_GUIDE.md` §4b。

**运维基线**：decode < 5 tok/s 或服务无响应 = 退化，修复 = 重启 Studio 服务
（`ssh mac@studio.local "kill $(pgrep -f mlx_vlm.server)"`，launchd 自动拉起，
加载约 2 分钟）。根因为连续运行 ~3 天后 APC/Metal 累积，建议每周重启一次。

## 2. 行情与持仓层（Futu OpenD）

**边界**：只读取数，只读契约，不做任何交易动作。

| 能力 | 入口 | 数据来源 | 范围 |
|---|---|---|---|
| 持仓分析清单 | `--portfolio futu` | OpenD `position_list_query`（REAL） | 股票 + ETF（`FUTU_INCLUDE_ETF`，fork 默认 true），仅 LONG |
| 自选分组清单 | `--portfolio futu-watchlist` | `get_user_security_group` / `get_user_security` | `FUTU_WATCHLIST_GROUPS`，默认「特别关注」；期权/期货自动跳过 |
| 持仓页同步 | WebUI「从富途同步」/ `POST /api/v1/portfolio/futu/sync` | `position_list_query` + `accinfo_query` | 见 §4 |
| 行情/筹码/资金 | `data_provider` 各 fetcher | AkShare/YFinance/Pytdx/TickPlus 等（上游优先级链不变） | A/港/美 |

前置条件：FutuOpenD 已登录（`lsof -nP -iTCP -sTCP:ESTABLISHED | grep futu` 有
外连即在线）。OpenD 掉线是唯一需要人工介入的环节（启动器已配开机自启）。

## 3. 资讯与宏观层

**边界**：抓取→去重→入库（`intelligence_items`）→按新鲜度过滤后进分析上下文；
只作证据材料，不直接产生交易信号。

- 默认 10 源（fork 换代后）：NewsNow `cls`/`cls-depth`/`fastbull`/`mktnews`/
  `wallstreetcn-quick`/`jin10`/`gelonghui`（带时间戳快讯）+ RSS MarketWatch/
  CNBC/SEC；无时间戳的热榜源（cls-hot、xueqiu-hotstock）已退役并在 bootstrap
  自动禁用。判据与选型规范见 `intelligence-sources.md`。
- 宏观：`fxmacrodata` 公共工具（Agent 侧按需调用），不发 API 密钥。
- 网络前提：本机 fake-IP 代理需 `NEWS_INTEL_TRUSTED_CIDRS=198.18.0.0/15`
  （仅放行源校验，默认空=上游严格 SSRF 校验）。
- 分析过滤：`published_at` 非空且 3 天窗口内才进入 prompt；拉取失败不阻塞分析。

## 4. 组合/持仓管理模块（WebUI「持仓管理」页）

**边界**：本地账本模型——持仓由**流水派生**（FIFO/AVG），不是实时快照存储。

| 子功能 | 数据来源 | 说明 |
|---|---|---|
| 手工录入 | 表单 → `portfolio_trades` / `portfolio_cash_ledger` | 买入/卖出/现金事件；卖出有超卖校验 |
| CSV 导入 | 华泰/中信/招商模板 → 同上 | 解析-预览-提交两段式，dedup_hash 幂等 |
| **富途同步（fork 新增）** | OpenD 实时 → 合成镜像流水（`note=futu:sync:*`） | 重复执行=先删旧镜像再重写；期权/空头如实上报跳过；保证金数据随响应返回、不落库 |
| 组合快照 | 派生（流水+日线/实时价+汇率缓存） | `GET /portfolio/snapshot`，支持 `account_id` 省略=全组合聚合 |
| 风险分析 | 快照 + 决策信号库 | 集中度/回撤/止损距离/AI 风险信号；阈值 `PORTFOLIO_RISK_*` |
| 全组合/单账户切换 | 页面「账户视图」下拉 | 全部账户=只读聚合；写操作（录入/导入/富途同步）须先选定单一账户 |

汇率：`portfolio_fx_rates` 缓存，同步与手动刷新触发更新；缺汇率时 1:1 兜底并
标 `fx_stale`。账户基币种建议 CNY（全组合聚合口径）。

**富途保证金账户的表示限制（须知）**：负现金=融资负债、空头腿、期权腿都无法
被"流水派生多头"模型忠实表达——同步以 `margin` 实时区块 + `skipped` 清单如实
呈现，而不是伪造流水。看真实风险请以富途 App 的保证金报告为准，本模块负责
统计口径的持仓估值与信号关联。

## 5. AI 决策信号与回测闭环

**边界**：信号是分析结果的**结构化副产品**；回测只做事后评估，不做信号寻优
（无泄漏设计见下）。

- 提取：每次分析成功 → `decision_signal_extractor` 把报告 JSON 规范为
  `(symbol, action, score, horizon, 证据)` 落库（`pipeline.py` 历史保存后钩子）。
- 评估：`BACKTEST_ENABLED=true` 时按 `BACKTEST_EVAL_WINDOW_DAYS=10` 对到期信号
  计算结果（涨跌 vs 中性带 `BACKTEST_NEUTRAL_BAND_PCT`），版本 `v1.1`；
  `BACKTEST_MIN_AGE_DAYS=14` 防用未来数据。入口：CLI `--backtest` 或
  `GET /api/v1/backtest/*`；策略/技能维度胜率经 `get_*_backtest_summary` 工具
  反哺 Agent 权重。
- 再评估：`decision_signal_reassess_service` 支持行情修正后重算。
- 消费端：持仓页「AI 风险信号」卡片、告警规则（`alerts`）、Telegram 报告尾部。

## 6. 策略层

- `strategies/*.yaml`（Agent 技能 schema）：上游 15 + fork 3 个美股杠杆 ETF
  模板（`leveraged_etf_trend` / `volatility_target` /
  `leveraged_bull_bear_rotation`），规则要点：趋势闸门一票否决、捕获率<2x 判
  损耗、事件日前降杠杆、禁止定投 3x、禁止做空反向 ETF。
- `src/core/etf_rotation.py`（规则引擎，无 LLM）：A 股 ETF 轮动 + 内置回测与
  参数扫描，CLI `--etf-rotation`。
- `src/services/screening/strategies/`：选股引擎独立体系，与上面两套不混用。

## 7. 调度与推送

- 调度：`WEBUI_ENABLED` + 定时器（默认每日美股收盘后）；进程锁防并发；
  `--force-run` 越过节假日判断。
- 推送：Telegram（当前主通道）；企业微信/飞书/Discord/Slack/邮件按 `.env` 开关。
- 报告：`reports/report_YYYYMMDD*.md` + 决策仪表盘渲染。

## 8. 数据与状态位置

| 数据 | 位置 | 备份要点 |
|---|---|---|
| 主库（信号/组合/资讯/历史） | `data/stock_analysis.db` | 单文件，直接拷走 |
| 配置 | `.env`（含密钥，**勿入库**） | 模板=`.env.example` |
| 报告 | `reports/`、日志 `logs/` | 可不备 |
| Studio 模型 | `~/.cache/huggingface`（mac@studio） | 重下成本高，勿清理 |

## 9. 运行手册（速查）

```bash
# WebUI（分析任务/持仓页/设置）
cd /Users/azhong/daily_stock_analysis && .venv/bin/python main.py --webui-only
# → http://127.0.0.1:8001

# 立即跑持仓清单 / 自选分组清单 / 指定标的
.venv/bin/python main.py --portfolio futu
.venv/bin/python main.py --portfolio futu-watchlist
.venv/bin/python main.py --stocks TQQQ,SOXX --force-run

# 富途组合同步（WebUI 按钮等价的 API）
curl -X POST "http://127.0.0.1:8001/api/v1/portfolio/futu/sync?account_id=1"

# 回测评估 / 信号看板
.venv/bin/python main.py --backtest
curl "http://127.0.0.1:8001/api/v1/decision-signals/summary"

# 本地推理健康检查 / 重启
curl -s http://studio.local:8000/v1/models
ssh mac@studio.local "kill \$(pgrep -f mlx_vlm.server)"   # launchd 自动拉起
```

## 10. 已知边界与待办

- Studio 服务长跑退化：靠每周重启规避（cron 待配）；根治需换 mlx_lm 文本专用
  管线或上游修 APC（已记录 A/B 数据）。
- 组合模块不支持期权/空头/融资负债的派生计算（§4），保证金风险看富途端。
- 上游固有测试缺陷 2 项（scheduler 进程组、深层 appendix JSON）与本 fork 无关，
  候选上游 PR。
- 行情源偶发限流（akshare/东财熔断）：已有降级链，持续观察 DSA-04。
