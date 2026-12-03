# 滚动施工清单：性能、数据源及生产稳定性

审查时间：2026-11-28 08:56 HKT；基线 `28d13dd`。唯一活跃施工入口，取代原 `docs/ToDo.md` / `doc/ToDo.md`。本次仅审查，不修改生产服务、配置或数据。

## 1. 现场故障证据

| 现象 | 最新日志证据 | 判断 |
|---|---|---|
| 宁德时代 18% 卡住 | 11-27 21:56:04 提交；21:57:35 日线完成（91.32s）；21:57:40 腾讯行情成功；21:57:44 开始 `ak.stock_cyq_em`，截至次日 08:55 未见返回或终态 | 超过 10 小时，最后可见阻塞点为东财筹码 |
| A 股大盘复盘 | 11-28 08:41:09 开始获取指数；08:41:12 efinance JSON 失败，08:55 未见终态 | 指数 fallback 待定位；新浪指数调用亦无显式超时包装 |
| 美股普通分析慢 | 08:36:27 开始 LLM，08:37:46 `openai/auto` invalid_json，08:38:24 deepseek-flash fallback 成功 | 模型阶段 117.08s，非单纯行情问题 |
| Agent 消耗高 | 08:43:58 完成 126.4s / 312439 tokens；08:47:09 完成 297.3s / 403076 tokens；08:54:26 完成 143s / 367949 tokens | 累计 token，需区分输入输出及缓存；有重复取数证据 |
| 页面仍响应 | 08:53–08:55 每约 30s 请求任务、历史、自选相关七个接口，HTTP 200 | 不是整体 API 宕机，优先处理后端阻塞 |

## 2. 数据源健康与替代方案

状态来自实际运行日志而非供应商全网可用性保证。未重新发起付费请求或外部独立在线探针。所有替代须实测对应市场、权限、字段、时间戳和复权口径后启用。

| 能力/来源 | 当前证据 | 优先替代/处理 |
|---|---|---|
| efinance（东财日线） | 300750 经 SSL EOF、多次重试，61.88s 后失败 | 验证现有 Futu OpenD、Pytdx、Baostock A 股日线权限；AkShare 新浪备选；避免同一东财上游叠加重试 |
| AkShare 东财/新浪日线 | 东财失败后新浪成功，总耗时 29.43s | 保留新浪备选，按 endpoint 独立统计健康 |
| 腾讯实时行情 | 300750 4.74s 成功，多只 A 股成功 | A 股优先候选，检查报价日期/时间而非将旧收盘当实时 |
| AkShare 东财筹码 | 300750 未返回；美/港股、ETF 不支持 | A 股可选能力有界超时后跳过；无等价替代时明确缺失，不能虚构筹码 |
| A 股指数 | efinance JSON 失败，后续无完成证据 | 验证已有腾讯/新浪/东财单股/TickFlow 指数专用路由；保持 canonical ID |
| A 股全市场快照 | 00:15 sina 超时、efinance JSON 失败、akshare_em 断连；00:16:50 em_datacenter 成功 5221 行 | 验证 em_datacenter 覆盖率、新鲜度和字段后提升优先级；Tushare 等已授权源备选；不可随意用单股报价拼全市场 |
| Yfinance 美股 | SPY、TQQQ、SPCX 日线 0.23–0.52s 成功，报价及 4 个指数成功 | 保留为当前首选候选；验证 Longbridge/Futu 或 Finnhub/AlphaVantage 能力及权限后备用 |
| 港股、Futu、Pytdx、Baostock、Longbridge、TickPlus/TickFlow、Tushare 等 | 本次无针对相应市场/能力独立成功证据 | 使用已有 registry/Data Center 实测，不能因 SDK 安装就显示健康；不自行新增付费源 |
| 新闻、宏观、通知 | 08:53 Agent 宏观工具调用；08:38:27 Telegram 成功；新闻覆盖率未确认 | 保留已配置渠道，核验来源时间、相关性、超时和空结果 |

## 3. P0：解除永久卡死

> 2026-11-28 施工记录：DSA-17 / 18 / 12 / 19 全部 COMPLETED，已移出活跃清单。
> 验收证据见 §6「P0 验收证据」。P1 现可安全开工（DSA-04 依赖项已解除）。

## 3b. P0-新：网页验收发现（2026-11-28 10:46，用户指示优先）

> 2026-11-28 施工记录：DSA-22 / DSA-23 / DSA-24 全部 COMPLETED，已移出活跃清单；
> 含真实前后端联合验收（重启演练 + 真实问股会话 + 真实刷新计时），见 §P0-新 验收记录。
> 巡检新发现 DSA-25（回测同步阻塞）已登记 P1。

## 4. P1：速度与数据源稳定性

> 2026-11-28 施工记录：DSA-09、DSA-20、DSA-04 COMPLETED，已移出活跃清单；验收证据见 §7 及下方。

- [ ] **DSA-05 | READY | 模型输出与路由预算**：已有 `LLM_REQUEST_TIMEOUT_SECONDS` 但仍发生 invalid_json 和 117s fallback。核验普通报告与 Agent 的实际模型、参数、JSON schema、输出截断和累计重试预算，优先经基准验证的模型，不擅自走付费路由。验收：无效 JSON/超时分类清楚、有限回退、缺字段不补造；显示实际模型及耗时。
- [ ] **DSA-21 | READY | Agent Token 和重复工具**：针对 31–40 万累计 token 实测样本审查 `src/agent/runner.py:452–571`、chat_context 压缩保护与工具输出；同一 SPY 日线曾同秒重复获取。复用请求级缓存、事实摘要、输出预算，合理选择策略，普通分析优先轻量管线。验收：同样本对比步数、输入/输出/cache token、耗时、报告质量；目标累计 token 降低至少 50%，不牺牲关键事实。
- [ ] **DSA-08 | READY | 新闻和能力缺失**：Telegram 已成功，移除旧未配置通知问题；保留新闻、宏观、海外基本面、筹码、名称覆盖评估。验收：无新闻、有新闻、过期新闻、不可用能力区分，失败不阻塞分析，权限可诊断。
- [ ] **DSA-06 | READY | 报告币种及事实一致性**：11-28 SPCX 美股报告仍显示点位“元”，ANT 样本亦有类似写法；检查 prompt、renderer 和通知渠道，币种按真实资产数据，不按语言推断；缺失指标 N/A，非交易日、行情日期、推送时间及减仓分类明确。验收：USD/HKD/CNY/未知币种及 ETF fixture，Web/Markdown/Telegram 一致。

## 5. P2：剩余生产质量任务

- [ ] **DSA-01 | READY | 全量回归**：pytest 已安装，Futu 与情报 60 项已通过；尚未完成全量 CI。独立测试环境执行离线 pytest、CI gate 和受影响客户端构建，记录真实结果，保护生产环境。
- [ ] **DSA-03 | READY | 情报出网部署边界**：旧无条件 fake-IP 豁免已改为 `NEWS_INTEL_TRUSTED_CIDRS` opt-in，情报回归通过；只剩部署边界审核，默认严格保护、受控环境、最小权限，不扩大允许范围或进行攻击复现；公开部署前审核配置及日志隐私。
- [ ] **DSA-07 | READY | 实例启动和日志治理**：原端口 8001 占用问题当前 API 已响应，但尚未重验启动流程；普通日志约 3MB、debug 约 24MB，审查轮转/保留及敏感字段脱敏。验收：单实例启动/停止与健康诊断、日志轮转明确，不自动杀进程。
- [ ] **DSA-10 | READY | 跨市场资产契约**：验证 A/H/US 股、ETF、指数及其他已声明支持市场的 canonical ID、交易所时间、半日市、复权、币种与数据新鲜度；CLI/API/DB/报告一致。
- [ ] **DSA-11 | READY | 回测和决策质量**：验证时间锚点、未来数据隔离、费用、样本偏差和不可交易条件；固定手算及时间外样本，不承诺实盘收益。
- [ ] **DSA-13 | READY | SQLite 和持仓恢复**：副本备份/恢复/迁移、锁竞争及记录关联验收；新 Futu margin sync 幂等、数量/币种/资产类型，只读验证，不修改真实账户。
- [ ] **DSA-14 | READY | 全客户端契约**：任务进度、Data Center、历史、选股、持仓、问股、设置、告警、决策、回测；减少每 30s 重复 history 请求，SSE 重连及缓存有界；空数据与失败区分。验收 lint/Vitest/build/Playwright/desktop tests，UI 提供可复现证据。
- [ ] **DSA-15 | READY | ETF 研究质量**：已有三套杠杆 ETF 策略模板，不重复新增；TQQQ/SOXL/SOXX 样本核验杠杆、非杠杆因子、复利及跟踪风险、新闻相关性，不把公司财报套给 ETF。
- [ ] **DSA-16 | READY | 最终生产验收**：Mac mini 调度、Studio 本地推理优先，保护现有模型服务。代表性市场测 P50/P95、失败/部分完成率、队列等待、资源、成本与报告质量。建议初始目标普通单股和大盘 P95≤180s（区分模型慢与数据慢），Agent 有界预算；按实测调整。连续运行 24h 无永久 processing，门禁通过才宣告生产化。

## 6. 滚动清理及施工纪律

- DSA-02 已移出：Futu ETF 已配置化，34 项持仓测试通过（之前 33 项中 13 项失败或错误），新同步能力收敛到 DSA-13。
- 移除缺 pytest、Telegram 未配置两项旧具体问题；剩余验收收敛到 01/08。广告清理已有 `9161a0f`、`31047c2`，不重复施工。
- 2026-11-28 实测：`.venv/bin/python -m pytest -q tests/test_futu_portfolio_service.py tests/test_intelligence_service.py --tb=short`，60 passed in 7.94s；`scripts/check_ai_assets.py` 失败（根 AGENTS 缺失）。其他门禁未验收，不判为已修复。
- READY → IN_PROGRESS → COMPLETED，阻塞标记 BLOCKED，记录 session、执行者、文件所有权、测试证据、授权后 commit。完成验收后从活跃清单移除，保留必要证据。允许安全上下文内连续处理任务；不擅自提交、推送、重启服务、变更生产配置或调用付费模型。

### P0 验收证据（2026-11-28，session 自动施工）

**DSA-17 筹码调用超时 — COMPLETED**

- 改动：`data_provider/akshare_fetcher.py`（`get_chip_distribution`）改用既有 `_akshare_call_with_timeout` 包装 `ak.stock_cyq_em`，超时预算取 `self._history_call_timeout`；新增 `TimeoutError` 分支降级为 `None`，不再把异常抛进主链路。
- 复用说明：未新建进程封装，直接复用历史/市场统计已在用的可回收子进程封装，杜绝第二套超时实现。
- 边界保持：美股 / 港股 / ETF 仍在调用前直接返回 `None`，不发起请求、不计供应商失败。
- 测试：`tests/test_akshare_chip_distribution_timeout.py` 3 passed（走包装器并带 timeout、超时降级、不支持市场零调用）；既有 `test_akshare_history_timeout.py` / `test_akshare_market_stats_timeout.py` / `test_akshare_index_daily.py` 23 passed。
- 未验证项：300750 真实只读复验需外网与东财可用性，未在本轮联网执行（规则 §7 禁止虚构在线结果）。

**DSA-18 大盘数据阶段 deadline — COMPLETED**

- 改动：`data_provider/akshare_fetcher.py`（`get_main_indices`）把新浪指数 `ak.stock_zh_index_spot_sina` 也纳入 `_akshare_call_with_timeout`，与 `ak.stock_zh_index_daily_em` 口径一致。
- fallback：`data_provider/base.py::get_main_indices` 既有「逐 provider 尝试 + 异常继续 + 全失败返回空列表」链未被削弱；空列表作为缺口信号交给上层标注，而不是整阶段抛错。
- 测试：`tests/test_market_index_stage_deadline.py` 3 passed（包装器带 timeout、首源挂起时 fallback 仍出数、全失败返回 `[]`）；`test_efinance_main_indices.py` + `test_a_share_index_data_routing.py` + `test_akshare_market_stats_timeout.py` 51 passed。

**DSA-12 Web/API 任务终态和资源恢复 — COMPLETED**

- 根因：Web 队列走 `AnalysisService.analyze_stock` → `pipeline.process_single_stock`（单股直调），**绕过**了 `_DaemonThreadStockExecutor` 的槽位超时回收，卡死任务会永久占住 `max_workers` 容量。
- 改动：`src/services/task_queue.py`
  - `TaskInfo` 新增 `last_heartbeat` / `started_monotonic` / `timed_out`（内存字段），`to_dict` 派生出 `elapsed_seconds` / `stalled_seconds`，不泄漏 monotonic 基准；
  - `_task_deadline_seconds()` 复用 `PER_STOCK_TIMEOUT_SECONDS` 作总预算，加 `_DEADLINE_GRACE_SECONDS=60` 收尾宽限；配置为 0 时不设预算（守上游语义）；
  - `_start_deadline_watchdog()` / `_finalize_timed_out_task()`：超时把任务钉在 FAILED 并按 dedupe_key 释放槽位，幂等；
  - `_call_with_soft_timeout()`：在工作线程内给阻塞调用套软超时，队列线程与请求立即拿回控制权；
  - `_execute_task` 完成/失败分支增加终态保护，**晚到结果或异常不再覆盖已定终态**；进度回调同时刷新 heartbeat。
- 前端：`apps/dsa-web/src/types/analysis.ts`、`hooks/useTaskStream.ts` 透传 `timedOut` / `elapsedSeconds` / `stalledSeconds`，UI 可区分排队 / 慢 / 超时；`npx tsc --noEmit` 通过。
- 测试：`tests/test_task_queue_deadline_recovery.py` 7 passed（挂起任务释放槽位、软超时立即归还、晚到结果不覆盖终态、终结幂等、心跳区分慢/停滞、预算为 0 关闭、预算含宽限）；`test_task_queue_config_sync.py` + `test_analysis_api_contract.py` + `test_analysis_metadata.py` + `test_run_flow.py` 187 passed。
- 未验证项：真实前端 Playwright 冒烟与 24h 长跑属 DSA-14 / DSA-16 验收范围。

**DSA-19 治理门禁恢复 — COMPLETED**

- 根因：上一轮「md 归到 doc/」把 `AGENTS.md`（治理唯一真源）与 `MODIFYINGS.md` 挪进 `doc/`，导致 `CLAUDE.md` 软链悬空、`scripts/check_ai_assets.py` 直接失败，且 `doc/AGENTS.md` 与根文件形成双真源。
- 改动：`AGENTS.md` / `MODIFYINGS.md` 复位到仓库根（`CLAUDE.md -> AGENTS.md` 重新可解析），删除 `doc/` 内同名副本；`README.md` 代理说明链接改回 `AGENTS.md`；`.gitignore` 的 `doc/ToDo.md` 规则在 macOS 大小写不敏感文件系统上会误伤唯一的活跃入口 `doc/todo.md`，已加注释并保留精确大写模式，确保 `doc/todo.md` 可入库。
- 验证：`python scripts/check_ai_assets.py` → `[ai-assets] OK`；`git check-ignore doc/PROJECT_REVIEW.md` 为 ignored（本地审查产物按既有规则不入库）。
- 唯一活跃入口：`doc/todo.md`（本文件），其余 `ToDo` 引用仅为历史说明。

### P1 验收证据（2026-11-28，session 自动施工）

**DSA-09 累计请求预算及隔离 — COMPLETED**

- 根因（三处"没有上限"的等待，逐条对应任务描述）：
  1. `data_provider/base.py::_call_fetcher_method`（原 `base.py:809`）：只有装了 `StockCancellationToken` 才走可中断循环；Web/队列路径没有 token，直接 `with lock:` **无超时**。一个卡死的 fetcher 调用会把后续所有调用永久堵在锁上。
  2. `data_provider/efinance_fetcher.py`：东财日线两处 `timeout=60` 硬编码，**单次调用就超过整条日线阶段预算**（60s > 45s 目标），一个挂起请求会吃掉整个单股日线窗口，fallback 根本没机会跑。
  3. `src/services/screening/snapshot.py`：新浪 / em_datacenter 分页循环只有**每页** HTTP 超时，没有**总**预算；慢速滴灌或 429 退避下会一直翻页，外层 `call_with_timeout` 早已放弃但线程还在持续发请求。
- 改动：
  - `data_provider/base.py`
    - 新增 `StageBudgetExceeded(DataFetchError)`，与既有"全源失败"语义兼容，调用方无需改动；错误文本点名阶段，便于日志区分"慢"与"坏"。
    - 新增预算设施 `get/set_stage_budget_seconds` / `stage_deadline` / `resolve_stage_remaining` / `ensure_stage_budget`；`daily_data` 默认 45s、`realtime_quote` 默认 30s，环境变量 `DAILY_STAGE_BUDGET_SECONDS` / `REALTIME_QUOTE_STAGE_BUDGET_SECONDS`，`0/off/false` 关闭——与既有 `SCREENING_SOURCE_CALL_TIMEOUT_SEC` 的开关习惯一致，不引入第二套语义。
    - `_call_fetcher_method` 新增 `lock_deadline` 关键字参数：无 token 时也按 50ms 切片轮询并在预算耗尽时抛 `StageBudgetExceeded`；有 token 时行为不变。**这是唯一修改点**，没有再写第二套锁。
    - 日线主链（美股专用路由 + 通用 A 股/港股循环）、CN 指数日线链、CN 指数报价链、A 股报价链、`_try_fetcher_quote`、名称/列表/筹码/预取调用全部接入预算：链头检查剩余预算，锁等待带 `deadline + 5s` 宽限。
    - `StageBudgetExceeded` **不计入数据源熔断**（`_record_daily_source_failure` 不调用），避免把"预算用尽"误记为供应商故障而误开熔断。
  - `data_provider/efinance_fetcher.py`：两处 `timeout=60` 改为 `_ef_history_call_timeout()`，统一读 `EFINANCE_CALL_TIMEOUT`（默认 30s ≤ 45s 阶段预算）。
  - `src/services/screening/snapshot.py`：新增 `_pagination_deadline()` / `_ensure_pagination_budget()`，新浪与 em_datacenter 分页每轮先校验总预算，超出抛既有 `SourceCallTimeout`（复用既有异常类型，不新增异常体系）。
- 复用说明（规则 §8）：预算复用 `PER_STOCK_TIMEOUT_SECONDS` 之外的既有超时语义（`EFINANCE_CALL_TIMEOUT`、`SCREENING_SNAPSHOT_CALL_TIMEOUT_SEC`、`SourceCallTimeout`、`_akshare_call_with_timeout`、`StockCancellationToken`）；未新增线程/子进程封装。
- 测试（全部真实执行，无 mock 掉被测逻辑）：
  - `tests/test_daily_stage_budget.py` **9 passed**：默认预算 45/30；`off` 可关闭；**锁被挂起调用占用时新请求 ≤8s 内返回并抛 StageBudgetExceeded**；预算耗尽后不再尝试后续源；预算内 fallback 仍正常（空结果 → 下一源成功）；429 / 空 JSON 分类有界（<2s）；锁短暂占用仍能成功且只调用一次；日线与报价预算互相独立。
  - `tests/test_pagination_and_call_timeout.py` **4 passed**：分页总预算能终止持续返回满页的源（实测请求数 <50，未加预算前会无限翻页）；`off` 时退化为原行为；`_fetch_sina` 真实循环受预算约束；efinance 两处调用均走共用常量、且单次 ≤45s、源码不再出现 `timeout=60`。
  - 回归：`test_pipeline_timeout_isolation.py` / `test_akshare_history_timeout.py` / `test_market_index_stage_deadline.py` / `test_a_share_index_data_routing.py` / `test_efinance_main_indices.py` 合计 **94 passed**；`-k "screening or snapshot or data_provider or realtime_quote or get_daily"` **826 passed**；`-k "task_queue or analysis_api or analysis_metadata or run_flow"` **197 passed**。
- 顺带修复（DSA-19 遗留，施工中发现）：`git check-ignore -v doc/todo.md` 显示 `.gitignore:107 doc/ToDo.md` 仍命中了 `doc/todo.md`——macOS 大小写不敏感使**任何** `ToDo.md` 模式都会连唯一的活跃施工入口一起忽略。改为 `ToDo.md` + `!doc/todo.md` 否定规则，验证结果：`doc/todo.md` 已可入库（`?? doc/todo.md`），根 `ToDo.md` 与 `doc/PROJECT_REVIEW.md` 仍被忽略；`scripts/check_ai_assets.py` → `[ai-assets] OK`。
- 未验证项：真实 300750/002594 只读复验与"单股日线 ≤45s"的实测 P95 需要外网与东财/新浪可用性，本轮按规则 §7 不做在线探针，留给 DSA-01 / DSA-16 的实测口径；screening 全市场快照的实际端到端耗时同属该项。

**DSA-20 大盘上下文去重 — COMPLETED**

- 现状核对（规则 §8 避免重复实现）：`daily_market_context.py` 的 `get_context` 已有 `self._lock` + 跨进程 `try_acquire_market_review_lock`（`market_review_lock.py`，flock + 进程内 `_market_review_running` 双保险）+ 同日历史复用 `_load_same_day_history`。**"同市场同交易日只生成一次复盘"已由既有架构保证**，本轮不重写这套锁。
- 真实缺口：锁竞争等待循环 `_wait_for_market_review_history_after_lock` 只有次数上限（40 次 × ≤5s ≈ 200s），**没有墙钟上限**——持锁方挂起时，独立个股分析最多被拖住 200s，违反"独立个股不被复盘卡住"。
- 改动：`src/services/daily_market_context.py`
  - 新增 `_MARKET_REVIEW_LOCK_WAIT_MAX_SECONDS = 45.0`，等待循环每轮先校验墙钟，超限降级返回 `None`（个股继续分析，缺大盘上下文）；
  - 每轮 `time.sleep` 收敛到 `min(wait_interval, remaining)`，杜绝最后一次 5s 尾巴超时。
- 施工中发现并修复的次生缺陷：`market_review_lock_path` 回退到 `./data/market_review.lock`，与**正在运行的生产实例共享同一把 flock**。测试传入无 `database_path` 的 stub config 时会去争用生产锁，导致 `test_daily_market_context` 单测从正常的 <1s 变成 128s 假失败（实测生产实例 PID 75401 于 08:41 持锁未放）。已在 `tests/conftest.py` 增加 autouse fixture，把锁路径重定向到每会话 tmp 目录，测试恢复隔离。
- 测试（真实执行）：`tests/test_daily_market_context_dedup.py` **4 passed**（3 股并发同市场仅生成 1 次复盘、锁竞争墙钟上限降级 <5s、sleep 不越过预算、持锁方完成后等待方复用历史不再二次生成）；既有 `test_daily_market_context.py` 31 项 + `test_pipeline_daily_market_context.py` 等 13 项 **44 passed**。
- 未验证项：真实 Studio 推理下的端到端复盘耗时属 DSA-16。

**服务重载与 300750 / SOXL / 大盘复盘真实验收（2026-11-28 10:29–10:43）**

- 「服务器内部错误」根因：非代码缺陷，而是**后端进程 75401 在 09:59 无优雅关闭日志地消失**（会话 shell 回收把 `&` 脱管的孤儿进程带走），8001 无监听时前端把连接失败统一渲染成内部错误。旧实例 `logs/stock_analysis_20261127.log` 末尾全是 HTTP 200，**运行期未产生任何 500**。
- 修复与验证：以受管后台任务重启服务（进程不随会话 shell 退出）；重载实例提交 300750/SOXL/大盘复盘，**三者全部到终态、无卡死、无永久 processing**：
  - SOXL：10:30 提交 → 10:31:45 completed（日线经 Yfinance 0.93s，筹码"美股不支持"直接返回不阻塞）；
  - 大盘复盘（cn）：10:31:29 开始 → 10:32:41 success（长度 4878），**此前 08:41 起挂死 10+ 小时的指数阶段本次正常收敛**；
  - 300750：10:39:58 提交 → 10:43:47 completed（东财日线 TimeoutError 后新浪备选成功；`ak.stock_cyq_em` 筹码 3s 内 RemoteDisconnected 被 `DSA-17` 捕获降级 `None`，主链路继续）。
- DSA-12 观测字段端到端打通：验收时发现 REST 列表端点逐字段构造 `TaskInfo` **漏传** `timed_out/elapsed_seconds/stalled_seconds`（前端 `useTaskStream` 已就绪但拿不到值）。补 `api/v1/schemas/analysis.py` 三字段 + `api/v1/endpoints/analysis.py` 经 `to_dict()` 派生透传（`_task_observed_seconds` 对无 `to_dict` 的旧/桩对象 fail-open）。重载后实测 processing 任务返回 `timed_out=false, elapsed=52.9, stalled=52.8`，字段生效。
- 契约测试：新增 `tests/test_api_error_handler.py` 6 passed（未处理异常→500 结构化 internal_error、不可 print 异常、HTTPException dict 透传、422 非有限浮点序列化为字符串不二次崩溃、DEBUG 级别 detail 控制）；`tests/test_analysis_api_contract.py` 新增 2 passed（超时字段透传 + legacy 桩 fail-open），合计 125 passed。
- 全量离线基线（P0+P1 改动后）：`pytest tests -m "not network"` → **9341 passed / 43 failed**；43 项**全在 `test_system_config_service.py`**，`git stash` 到原始版本单跑同样 4 failed（246 passed），确认**非本轮改动引入**。单跑与全量数目差异（4 vs 43）源于该套件依赖真实 `.env`/进程环境的用例污染（如 ANSPIRE/LLM 通道配置），属上游测试隔离问题，记为 DSA-01 待办，不阻塞 P0/P1 验收。

### P0-新 排查结论（2026-11-28 11:0x，session 自动施工）

**DSA-24 美股问股 stock_scope_violation — 排查记录（后续已验收，见下方「P0-新 验收记录」）**

- 真实复现：`/api/v1/agent/chat` 会话 `dsa24-repro-003`，消息「SOXL 走势如何，现在适合买入吗」→ Agent 自述行情/K线/技术工具「全部返回 stock_scope_violation」，仅指数与板块类无 scope 约束的工具成功。截图证据与之一致。
- 根因链（两处独立缺口）：
  1. `src/agent/chat_object_decision.py::_OBJECT_QUESTION` 只覆盖「怎么样|如何」紧跟主语的少数形式，**不认「走势如何」「最近怎么样」「技术面如何」**。这类明确带代码的问句被判 `maintain`（不绑定目标）→ `agent_chat_session_service.py:232` 构造 `active=None` 的 **strict 空 scope** → `execution.py:351` 任何标的 `LookupError` → `:375/:387` 违规。实测 `"SOXL 走势如何"`→maintain、`"AAPL 最近怎么样"`→maintain。
  2. LLM 以 Yahoo 风格 `TQQQ.US` 复述代码时，parser canonical 为 `TQQQ.US`，与 scope 内 `TQQQ` 不相等（`usTQQQ`/`USTQQQ`/`tqqq` 均能正确归一到 `TQQQ`，仅 `.US` 后缀 miss）。
- 改动：`src/agent/chat_object_decision.py` 谓词表补「走势/行情/表现/情况/技术面/基本面」× 「怎么样|如何|怎样」组合与「最近|近期」前缀；`src/agent/tools/execution.py` 新增 `_strip_us_suffix_variant()`，strict 校验 LookupError 时对 `<TICKER>.US` 做一次剥离重试（仅接受仍命中 scope 的结果）。
- 测试：`tests/test_agent_chat_scope_recovery.py` **13 passed**，其中保护语义专项：`"今天大盘如何"/"最近有什么机会"/"它怎么样"` 仍不绑定标的；空 strict scope 拦截 `TQQQ`；`NVDA`/`600519` 不在 SOXL scope 内仍 `LookupError`；compare 场景 participants 正常。
- 回归：`-k "chat_object or agent_executor or agent_tool_surface or agent_active_stock or stock_scope"` **388 passed / 1 failed**，失败项 `test_chat_injects_compressed_history_before_report_context_and_current_user` 已 `git stash` 对照确认**原始代码同样失败**（非本次引入，属上游测试对历史注入顺序的既有脆弱点）。
- 待办：重启服务后跑真实 TQQQ/SOXL/SOXX/AAPL 会话验收（确认工具成功取数并出结论）。

**DSA-22 智能选股重启状态恢复 — 排查记录（后续已验收）**

- 真实证据链：旧实例日志 10:34:23–10:34:28 对 task `16d53c5c...` 连续 200（正常），新实例同 task 返回 `404 {"error":"screening_screen_task_not_found"}`（10:55）。
- 根因：`AnalysisTaskQueue.__init__` 仅 `self._tasks: Dict[...]`（`src/services/task_queue.py:264`），**纯内存、无 DB 恢复**；`screening_runs` 表在 `_service().screen()` **完成后**才 `save_screening_run`（`api/v1/endpoints/screening.py:214`）。任务飞行中重启 → 内存台账蒸发、DB 无记录 → 只能 404。
- 前端已有正确降级（非缺陷）：`isUnrecoverableScreenTaskError` 命中该 code 后 `clearPersistedScreenTask()` + 文案「选股任务不可恢复，请重新提交。」（`StockScreeningPage.tsx:145/120`），且刷新先走 `getRun(runId)` 再回退 task 轮询（`:1294`）。`static/` bundle（10:11）已含该逻辑。
- 缺口：① 飞行中 run 无「已中断」终态可查，用户只见 404；② 重启后遗留 pending/processing 无处收敛。拟修：`screening_runs` 增加 `status`（running/completed/interrupted）+ 提交即落库 + 启动钩子把上次遗留的 running 标记为 interrupted 并在详情里给出原因。

**DSA-23 热点题材评分全 100 / 覆盖不足 / 反复超时 — 排查记录（后续已验收）**

- 评分全 100（已实测数据佐证，`data/screening/hotspots.json` 12 条全 `heat_score=100.0`）：`industry.py::_board_heat_score` = `50 + change_pct*6 + max(0, 12-min(rank,12))`，上限 100。当日为**半导体板块暴涨日**（change_pct 12.48–15.0），`50 + 15*6 = 140 → 截断 100`；`change_pct ≥ 8.33` 即必然饱和，**rank 项完全失去区分度**。属公式压缩过度，非取数错误。
- 覆盖不足：详情端点实测 `光通信模块` → `stocks n=1, leader_stocks=1`。成分股抓取在 `screening_service.py:2340` 用 `ThreadPoolExecutor` + `_CONSTITUENT_WORKER_SLOTS` 限额，单源失败仅 `logger.info` 后 `continue`（`:2378`），东财/同花顺双源皆超时即退化为 1 条。
- 反复超时：日志 `screening.stock_board_concept_cons_em 调用超过 7.99977s，已放弃等待`（预算 `DSA_SCREENING_HOTSPOT_CALL_TIMEOUT_SECONDS = 8`）。**独立实测**：直连 `ak.stock_board_concept_cons_em("光通信模块")` 真实耗时 **79.18s 后返回 HTTP 502 Bad Gateway**（push2.eastmoney.com）——上游确实不可用，8s 预算是刻意的小时延权衡，不是 bug；但降级路径缺「覆盖率/新鲜度」可见性，前端只呈现 1 条而无告警。
- 另发现真实挂起：`GET /api/v1/screening/hotspots?refresh=true` **60s 无响应**（curl 超时），与「加载热点题材失败」直接相关，需在 DSA-23 内定位为端点级阻塞（刷新路径未受同一预算约束）。

### P0-新 验收记录（2026-11-28 18:0x–18:3x，session 自动施工）

**DSA-22 / DSA-23 / DSA-24 全部 COMPLETED（含真实前后端联合验收），移出活跃清单**

- **DSA-24 问股 scope 误报**：服务重载（18:16 起，加载修复代码）后真实会话验收——
  - `SOXL 走势如何，现在适合买入吗`（session dsa24-final-soxl）：success，**violations=0**，返回真实现价/趋势评分 35/100/+14.21% 当日行情，结论「不适合买入」；此前同句式全部工具被拦截。
  - `TQQQ 最近怎么样，用 TQQQ.US 的数据看下历史`（session dsa24-final-tqqq）：success，violations=0，含 `.US` 变体仍正确取数（现价 48.85/+7.88%，评分 21/100）。
  - A 股对照组 `600519 走势如何`（session audit-cn-600519）：success，violations=0，行情/筹码缺失标注规范——保护机制未误伤原路径。
  - 单测 `tests/test_agent_chat_scope_recovery.py` 13 passed（含越界股票仍被拦截、空 strict scope 仍全拦截）。
- **DSA-23 热点评分/刷新挂起/覆盖**：重载后真实 API 验收——
  - `GET /screening/hotspots?top=12&refresh=true&include_details=true`：**HTTP 200，20.3s 有界返回**（此前实测 60s+ 无响应）；12 条评分 **11 个不同值（93.0–95.5）**，不再全 100。
  - 详情 `光通信模块`：heat 93.6 且带区间语义。成分股上游 502 属东财当日真实故障（独立实测 79s 后 502），8s 预算+降级为正确行为，已在 payload.source_errors 可见。
  - 单测 `tests/test_hotspot_scoring_and_budget.py` 10 passed；screening 全量回归 161 passed；温和日公式与旧值逐项相等（无历史行为漂移）。
- **DSA-22 选股任务重启恢复**：**真实重启演练**验收——提交任务 `b33b1b2c...`（台账 running/progress=25）→ 飞行中 TaskStop 杀进程 → 重启 → 启动钩子自动标记 `interrupted`（含原因）→ 状态端点对该 task 返回 **HTTP 200 可诊断 failed 终态**（「服务在处理该任务期间被重启，任务已中断，请重新运行选股」），前端走既有 failed 分支展示；**从未提交过的 task 仍正确 404**（保护语义不变）。completed+run_id 场景从 screening_runs 恢复完整结果（单测覆盖）。
  - 单测 `tests/test_screening_task_ledger.py` 9 passed（幂等提交、进度写回、只标记 running、坏 DB fail-open、端点三态、内存任务优先）。

### 12 模块全功能巡检（2026-11-28 18:1x–18:4x，用户指示）

方法：对运行中服务逐端点真实调用 + 数据库直读交叉验证 + 前端 bundle 核对。判定口径：已通过=本次真实调用返回正确；部分可用=功能正常但有已记录缺陷；未验证=本轮未执行真实调用。

| # | 模块 | 判定 | 关键证据 |
|---|---|---|---|
| 1 | 首页-单股分析 | ✅ 已通过 | 300750/SOXL 真实任务 completed（§验收记录）；tasks/status/flow 端点 200 |
| 1 | 首页-批量分析 | ⚠️ 部分可用 | 提交路径同单股（POST stock_codes 数组），本轮未独立跑批量 3 股；归入 DSA-16 |
| 1 | 首页-大盘复盘 | ✅ 已通过 | market-review 72s completed，报告落盘 market_review_20261128.md（此前挂死 10h 场景已修复） |
| 1 | 首页-历史报告 | ✅ 已通过 | /history 200（19.8KB）、/history/stocks 10 条真实记录、markdown/news/diagnostics 子端点存在 |
| 2 | AI 问股 A股/美股/ETF | ✅ 已通过 | 600519/SOXL/TQQQ 三会话真实成功、violations=0（DSA-24 修复后）；港股会话未独立实测（工具链与美股 ETF 同路径）→未验证 |
| 2 | 策略选择/上下文压缩 | ⚠️ 部分可用 | /agent/skills 200（3.2KB）；压缩逻辑单测覆盖，真实长会话压缩未实测 →DSA-21 范围 |
| 3 | 智能选股 | ✅ 已通过 | DSA-23 修复+验收；13 个 screening 端点全部 200 |
| 4 | 持仓管理 | ✅ 已通过 | /portfolio/snapshot 200（total_market_value 29620.83 CNY、FIFO 成本、1 账户）、/risk 5.7KB、futu/status 返回 2 个真实 acc_id；只读验证未动账户 |
| 5 | AI 建议 | ✅ 已通过 | /decision-signals 72KB 真实信号（比亚迪 002594 等，关联 source_report_id=49）；latest/TQQQ 有数据 |
| 6 | 回测 | ⚠️ 部分可用 | POST /backtest/run 真实执行 600519：写库 6 条、engine v1.1、insufficient_data 为正确语义（当日分析无可评估未来窗口）。**缺陷：同步执行 ~3 分钟，HTTP 客户端 90s 超时（巡检第一次调用即超时）**——长任务应走任务队列或异步化 → 新登记 DSA-25 |
| 7 | 告警 | ✅ 已通过 | 真实创建 TQQQ price_change_percent 规则→test 端点评估 observed=+7.88% triggered→删除清理归零。Telegram 通道此前 08:38 实测成功（§1 现场记录），本轮未重复发送 |
| 8 | 数据中心 | ✅ 已通过 | /data/capabilities 200：providers(datasets/priorities/warnings) 完整，efinance configured、cn.realtime 优先级链含 tencent 首位（与实测一致） |
| 9 | 用量统计 | ✅ 已通过 | /usage/dashboard 200：1095 次调用、prompt 5.99M/completion 325K tokens 真实计数；period 枚举 today|month|all 文档化（未知值回落 month 为设计行为） |
| 10 | 系统设置 | ✅ 已通过 | /system/config 200（config_version+mask_token 脱敏正确）；写-生效链路未实际改动生产配置（规则 9 保护），归 DSA-05/07 |
| 11 | 后端服务 | ✅ 已通过 | 任务队列（watchdog/heartbeat/台账）、取消与并发（P0 回归 197 passed）、DB（新表自动建、49 条历史）、定时任务（RuntimeScheduler 启动日志正常） |
| 12 | 前端界面 | ⚠️ 部分可用 | bundle 新于源码（10:11 构建，含 taskMissing/重启文案）；`/` 200、静态资源 200。全量 Playwright 按钮级巡检未跑 → DSA-14 范围 |

新登记问题（合并入 P1，不重复已有任务）：


### 最终全功能回归（2026-11-28 19:5x–20:0x，独占运行）

- 本轮（全部修复后）：`pytest tests -m "not network"` → **9404 passed / 37 failed / 5 skipped**（7m16s）。
- 基线对照（`git worktree` 检出原始 `28d13dd`，同环境同命令）：**9334 passed / 37 failed**。
- **失败集合逐项 diff：完全一致（新增 0 / 消除 0 / 收集错误 0）**——34 个失败用例（另 3 项为 subtest 计数）全部为基线既有环境问题，集中在 `test_system_config_service.py`(27)/`test_system_config_api.py`(2)/`test_doctor_cli.py`/`test_fetcher_source_optimization.py`/`test_market_analyzer_generate_text.py`/`test_market_review_structured_fields.py`/`test_runtime_scheduler_service.py`，根因是真实 `.env` 通道配置被测试用例假设污染（上游测试隔离缺陷，已挂 DSA-01）。
- 本轮相对基线 **+70 passed**（新增测试：stage budget 9、pagination 4、market ctx dedup 4、api error handler 6、scope recovery 13、ledger 9、契约 2、其余 P0 套件）。
- 施工期间自查发现并已修复的唯一自引入回归：`tests/conftest.py` 锁隔离 fixture 曾无条件覆盖 `market_review_lock_path`，破坏 `test_relative_database_path_lock_follows_cwd` 的 cwd 语义断言；已改为仅重定向「会落到本 checkout data/ 目录的桩配置锁」，该用例及 246 项邻接测试恢复通过，最终全量确认零新增失败。
- 中途一次全量出现的 `test_multi_agent scope` 收集/失败为**并行 git stash 竞态**（stash 期间源码临时还原导致新测试 import 失败），独占重跑后确认与代码无关。教训已落实：全量回归期间禁止并行改动工作树。

**DSA-25 回测运行同步阻塞 — COMPLETED（2026-11-28 21:3x）**

- 改动：`POST /api/v1/backtest/run` 改为 202+`task_id`（复用 DSA-22 已验证的 `submit_background_task` 模式，参数校验保持同步 400）；新增 `GET /backtest/run/{task_id}` 轮询状态与类型化结果（结果契约漂移降级为可诊断 error，不 500）；前端 `backtestApi.run()` 内部改为提交+3s 轮询（15min 上限），**对外签名不变**，页面零改动，并支持 onTick 进度回调。
- 真实端到端验收（重载后）：提交 **5.4ms 返回 202**（此前同步 ~150s 顶穿 30s axios 超时造成假失败）；轮询 processing(10) → ~110s 后 completed(100)，result 与同步路径一致（processed=6/saved=6/insufficient=6，非交易日语义正确）；未知 task 返回 404 `backtest_run_task_not_found` 并说明重启丢失语义。
- 测试：`tests/test_backtest_async_run.py` 8 passed；回测全族（service/engine/summary/compat/async）**112 passed**；`tsc --noEmit` 干净；前端 `BacktestPage.test.tsx` 21 passed；`npm run build` 成功并已刷新 `static/`（未追踪，按既有构建部署方式，不入库）。

### 收尾全量回归（2026-11-28 21:3x，DSA-25 后独占运行）

- `pytest tests -m "not network"` → **9412 passed / 37 failed / 5 skipped**（7m07s）。
- 与原始基线 `28d13dd`（worktree 同环境）失败集合逐项 diff：**新增 0 / 消除 0**；34 个失败用例全部为基线既有环境问题（真实 `.env` 通道配置污染用例假设，归 DSA-01）。
- Git：`1748452..1bfe2cb` 共 10 个提交已推送 origin/main（DSA-19/17/18+12/09/20/24/23/22/12-followup/25），工作树干净。

**DSA-04 数据源健康矩阵与排序 — COMPLETED（2026-11-30）**

- 复用既有三套 CircuitBreaker（daily/realtime/chip），未新建健康体系：`realtime_types.CircuitBreaker` 新增只读 `snapshot()`（state/failures/cooldown_remaining_seconds/cooldown_active，不触发 OPEN->HALF_OPEN 迁移）。
- `data_capability_service`：provider 行注入 `health`（多 key 合并 worst-wins）与 `upstreams`；熔断打开本身就是运行证据，覆盖 `runtime_probe_not_performed` 的 unknown -> unavailable；`get_overview` 新增 `upstreams` 共享故障视图（eastmoney=efinance+akshare+tushare，落实"多个 SDK 不等于独立容灾"）。
- `api/v1/schemas/data_capability.py` 与静态 `docs/architecture/api_spec.json` 同步扩展（保序局部更新，避免全文件重排）；前端 `dataCapability` 类型/API 映射/DataCenterPage 渲染熔断证据行与共享上游卡片（含双语 i18n）。
- 真实运行证据（§日志）：`daily_data:cn:EfinanceFetcher` 10:33 连续失败熔断 -> 18:26 冷却完成进入半开 -> 半开失败再熔 -> 21:42 再冷却，「持续失败自动冷却、恢复有限探测」在生产中已按设计工作，此前只是不可见；本轮使其在数据中心可见。
- 测试：`tests/test_data_source_health_matrix.py` 12 passed（snapshot 状态机/只读性/hermetic 隔离、worst-wins 合并、unknown->unavailable 覆盖、fail-open、共享上游聚合与单源故障不误报）；能力+契约回归 80 passed；`-k "circuit or breaker or data_capability or data_source or realtime or screening_snapshot"` 236 passed；前端 DataCenterPage 测试 5 passed（新增熔断证据与共享上游渲染断言）、api 测试 170 passed、tsc 干净、bundle 已重建。
- 重载验收：`GET /data/overview` 真实返回 upstreams 5 组 + 每源 health（efinance/akshare upstreams=['eastmoney',...]，futu 无网络熔断 health=None 正确）。

**持仓「刷新数据」与「从富途同步」混淆 — COMPLETED（2026-11-30，用户报障）**

- 用户现象：「点刷新数据，富途持仓没更新」。排查结论（证据链）：
  1. `handleRefresh`（PortfolioPage.tsx:1323）只发 4 个本地 GET（accounts/snapshot/risk/events/brokers），**设计上不触发** `POST /futu/sync`；当天访问日志证实用户从未发起过 sync 请求（唯一一次 10:20:31 是诊断时手动触发）。
  2. 真正拉富途的是「从富途同步」按钮；且它在「全部账户」视图下被禁用（写范围保护），提示仅在悬停 title 中，几乎不可发现——这是用户"点了没反应/没同步"的直接原因。
  3. 同步链路本身健康：实测 sync 成功，SOXX 6->10 股真实仓位变化被准确镜像，现金回写（total_cash 1530.67 / equity 31147.94），OpenD 会话为即用即关（lsof ESTABLISHED=0 属正常）。
- 改进（不改变既有语义）：
  - 后端：`PortfolioFutuSyncService.last_sync_at()` 从 ledger `futu:sync:*` 流水取最大 created_at（纯 DB，OpenD 掉线也可显示，fail-open）；`list_status()` 响应带 `last_sync_at`；`PortfolioFutuStatusResponse` 新增该字段。
  - 前端：持仓页加载与「刷新数据」时调用 `getFutuStatus` 回填「最近同步」时间戳（原本仅内存态、点同步后才显示、刷新页面即丢）；「刷新数据」按钮新增 title 明确职责边界（本地重读 vs 富途拉取），中英双语。
- 测试：`test_portfolio_futu_sync_service.py` 9 passed（新增 last_sync_at 空->有、list_status 字段存在）；futu 持仓族 34 passed；api schema 29 passed；前端 tsc 干净、vitest 170 passed；重载后 `/futu/status` 实测返回 last_sync_at=2026-11-30T10:20:31。

## 3c. P1-新：DSA-26 美股大盘复盘 — COMPLETED（2026-11-30，用户指派；验收见下方「DSA-26 验收记录」）

目标：首页新增独立「美股大盘复盘」按钮，与 A 股复盘并行、独立保存/显示；复用 MarketAnalyzer + MarketReview + 任务队列，不重建分析系统。

### 实测数据可用性（2026-11-30 真实网络，非虚构）

| 类别 | 标的 | 实测结果 |
|---|---|---|
| 主指数 | SPX ^GSPC / IXIC ^IXIC / NDX ^NDX / DJI ^DJI / VIX ^VIX | 全可取；映射已存在，但 `_get_us_main_indices` 硬编码只返回 4 个（缺 NDX）→ 需补 |
| 科技/半导体 | QQQ 650.99 / SOXX 134.07 / SMH 440.06 | ✓ yfinance 0.5s |
| 杠杆 ETF | TQQQ 48.85 / SQQQ 45.76 / SOXL 36.57 / SOXS 52.94 | ✓ |
| 宏观 | 美元指数 DX-Y.NYB 104.15 / 黄金 GC=F 3681.8 / 原油 CL=F 83.85 | ✓；美债 ^TNX 1d 返 nan，需 5d 周期（^TNX 4.94 实测可取） |
| 行业轮动 | XLK 160.15 / XLF 57.16 / XLE 61.67 / XLV 184.19 / XLI 165.56 | ✓ |
| 美联储/CPI/PCE/就业 | 无免费行情接口；属事件类 → 走既有 news/intelligence 源，缺失明确标注「数据未覆盖」，不编造 |

### 架构现状与缺口

- 已具备：`run_market_review(override_region="us")`、`MarketAnalyzer(region="us")`、US_PROFILE、后端 `POST /market-review` 接受 `region`、历史按 region 落库、前端 `MarketReviewRegionSelector` 已含 us 选项。
- 缺口 1（并行阻塞）：`market_review_lock` 是**全局单锁**（模块级 `_market_review_running` + 单一 lock 文件），cn/us 无法同时执行（第二个 409）。→ 改为按 region 分锁，保持向后兼容。
- 缺口 2（内容）：US_PROFILE `has_market_stats=False/has_sector_rankings=False`，当前 US 复盘基本只有 4 个指数，缺用户要求的 8 节内容。→ 扩展 US 数据采集（指数补 NDX + 科技/半导体/杠杆 ETF + 宏观 + 行业轮动 + 市场广度/波动率代理），缺失标注不编造。
- 缺口 3（前端）：当前是 region 多选下拉，用户要「两个独立按钮、独立状态」。→ 首页拆成 A股 / 美股 两个按钮，各自独立任务状态轮询、独立历史展示。
- 缺口 4（交易日历）：US 需按美东时区 + 夏令时 + 节假日识别交易阶段。→ 复用既有 `market_phase_context`（已支持 us 时区），核对节假日。

### 施工顺序（分层，每层真实测试）

1. 后端：锁按 region 分（cn/us 并行）——解锁并行验收的核心前提。
2. 后端：US 数据层——新增 US 复盘数据获取（指数补 NDX；ETF/宏观/行业/广度），实测可用性已确认；缺失字段标注 `unavailable`。
3. 后端：US prompt/报告分节——对照 8 节要求组织，控制 token。
4. API：历史按 region 过滤；任务状态带 region；美股复盘端点贯通推送。
5. 前端：首页两个独立按钮 + 独立状态 + 独立历史。
6. 验收：A 股不受影响；美股全链路；双市场并行；真实测试后更新本清单。

### DSA-26 验收记录（2026-11-30 19:2x–20:5x，真实端到端）

**后端并行验收（服务重载后真实 API）**
- 同时 POST region=cn 与 region=us → **两个都 202 accepted**（task 9d1772b4… / a6063da6…），无 409 —— per-region 锁生效。
- 轮询证实真并行：poll 13 时 **us=completed 而 cn 仍 processing**；两者互不阻塞，最终都 completed。
- 美股报告（2390 字）覆盖用户 8 节要求：SPX/IXIC/NDX/DJI/VIX 指数表、SOXX/SMH 半导体强弱、三倍做多/做空半导体与做空纳指（空头挤压解读）、美元指数走强+10Y 近 5%+黄金涨/油回落、XLK/XLY 领先 vs XLV/XLP/XLU 落后的行业轮动、盘面信号 57/100（偏暖需观察）、明日计划（均衡偏进攻/4-5 成仓/触发失效条件）。
- 数据边界被模型采纳：报告明确「缺少涨跌家数、成交额汇总与资金流数据，行业 ETF 与杠杆 ETF 只能作代理指标」——未编造。
- 交易日锚定：报告日期 2026-11-27（美东假日后最近完成交易日），非执行时刻。
- A 股对照：region=cn 报告正常（2263 字），周六非交易日宽度数据缺失被正确标注为「不可验证状态」而非编造。
- 历史独立保存：analysis_history id=70(cn) / id=69(us)，context_snapshot.market_review_region 区分。

**前端（第 5 层）**
- HomePage：移除区域多选下拉，改为「A股大盘复盘」「美股大盘复盘」两个独立按钮；提交状态/通知/错误/轮询定时器全部按 region 键控，可并行提交、独立显示进度；报告视图共享单例展示最近完成的一份；历史报告页「重跑」按钮按 payload.region 对准市场；新增 i18n 键（中英）。
- 测试：HomePage.test 67 passed（7 处契约更新为双按钮）；全前端 vitest **1572 passed / 2 skipped**；tsc 干净；bundle 重建并部署（A股大盘复盘/美股大盘复盘文案已验证在产物中）。
- 顺带修复两个既有前端缺陷（全量 vitest 暴露）：
  1. `useTaskStream.test` 断言缺 DSA-12 新增的 timedOut/elapsedSeconds/stalledSeconds 字段（DSA-12 提交时漏跑前端测试，本次补齐契约）。
  2. `strategyText.ts` 缺 31047c2 引入的 3 个杠杆 ETF 策略中文案（leveraged_bull_bear_rotation / leveraged_etf_trend / volatility_target），前端策略名会 undefined；已按 YAML display_name/description 逐字节对齐补齐中英双语。
- 服务已重载（新 bundle + 全部后端改动），前端可直接强刷验证双按钮。

**遗留（转 DSA-16/DSA-14 验收范围）**：前端 Playwright 按钮级冒烟；24h 长跑。DSA-26 本体六层（锁/采集/注入/API/前端/验收）全部完成。

---

## 3d. Codex 代码审查结果（2026-11-30 21:3x，基线 08f945c..0ce296b）

**审查范围**：DSA-26（5 个提交）+ DSA-05 修复，共 20 个改动文件、+1177/-142 行。
**审查工具**：codexg 的 `codexg_review` 因仓库治理规则要求本地 OpenCode Worker，而 Worker 在只读沙箱启动阶段写日志被 EPERM 拦截（`~/.local/share/opencode/log/opencode.log`）无法运行；改用 `codexg_ask`（Codex CLI，read-only 沙箱）完成审查。
**结论**：**需修改后合入**。Critical 0 项；High 3 项、Medium 2 项、Low 1 项。以下每条均已由本地代码独立复核确认，非采信 reviewer 结论。

### High

**H-1｜跨进程全局锁与分区域锁不互斥（最严重）**
- 位置：`src/core/market_review_lock.py:60-67`（`market_review_lock_path`）、`main.py:622`、`bot/commands/market.py:90`
- 根因：全局键 `""` → 文件 `market_review.lock`，`cn` → `market_review.cn.lock`，`us` → `market_review.us.lock`，是**三个不同 inode**；`flock` 只对同一 inode 互斥。因此进程 A 持 `market_review.cn.lock` 时，进程 B 仍能成功取得 `market_review.lock` 运行 `both`，二者并发写 cn 的报告与历史。
- 加剧因素：`main.py:622` 与 `bot/commands/market.py:90` 调用 `try_acquire_market_review_lock(config)` **未传 region**，永远走全局文件锁，与 API 的分区文件在跨进程下完全可重叠。内存集合 `_market_review_running_keys` 只覆盖单进程，无法补救。
- 影响面：单进程内并行（API 场景）验证通过，但 **CLI / Bot / 多进程 web worker 场景下并行隔离实际失效**。
- 修复建议：建立统一的跨进程两层协议——各 region 先取公共协调文件的**共享锁**，再取自身**排他锁**；组合任务（`both`/`None`）只取公共文件**排他锁**。同时让 `main.py` 与 Bot 传入真实 `override_region`。补多进程测试：`cn↔us` 可并行、`both↔cn/us` 双向阻塞、API/CLI/Bot 交叉阻塞。

**H-2｜采集器 15s 墙钟预算未传入 yfinance 网络调用**
- 位置：`data_provider/us_market_review_fetcher.py:154-172`（`_batch_download`）
- 根因：`remaining = deadline - time.monotonic()` 仅作**前置检查**，`yf.download(...)` 没有接收 `timeout=` 参数。网络卡死、代理异常或 Yahoo 长时间无响应时，主复盘会远超 15s，fail-open 只能在请求**返回之后**才发生——相当于预算形同虚设。
- 修复建议：将 `remaining` 显式传入 `yf.download(timeout=remaining)`（需确认锁定依赖版本支持；不支持则用可取消的执行边界包装），并把超时单独归类为 `timeout` 而非混入 `error/no_data`。补一个「模拟阻塞调用」测试，断言在预算内返回。

**H-3｜前端 per-region 轮询存在重叠执行与卸载后泄漏**
- 位置：`apps/dsa-web/src/pages/HomePage.tsx:989-1098`（`pollMarketReviewStatus`）
- 根因一：`window.setInterval(() => { void poll() })` 用**固定间隔**触发异步 `poll()`，不等待上一轮完成。若第 1 轮 `getStatus()` 慢返回 `processing`，第 2 轮先返回 `completed` 并 `stopMarketReviewPolling` 清掉 interval，随后第 1 轮才返回，会**把「进行中」重新写回通知**（旧响应覆盖新终态）。`attempts` 也是共享可变计数，重叠执行会相互干扰。
- 根因二：若卸载发生在首次 `await poll()` 期间，cleanup（`:341-349`）只能清掉**已存在**的 timer；该请求恢复后在 `:1091` 仍会 `setInterval` 创建一个 cleanup 已无法捕获的定时器，并对已卸载组件 `setState`。
- 修复建议：改为**串行 `setTimeout`**——仅在当前请求完成、任务 generation 仍有效且组件仍挂载时才排下一轮；用 `AbortController` 或 generation ref 在 cleanup 时忽略过期结果。每个 region 保存 `{taskId, generation, timer}`，所有状态更新前先校验是否为当前任务。补 fake-timer 用例：慢 pending 后快 completed、卸载时首轮未完成、同 region 切换新 task。

### Medium

**M-1｜缺目标日 bar 时会把旧 bar 标为 ok，且 prompt 不展示 as_of**
- 位置：`data_provider/cross_asset_fetcher.py:129-161`（`_filter_close_to_target`）、`us_market_review_fetcher.py:196-204,245-251`、`src/market_analyzer.py:2342-2350`
- 根因：`_filter_close_to_target` 只保证「**不晚于**目标日」（`row_date <= trade_date` 全部保留，取最后一根），但**不保证等于目标日**。例：目标 11-27，而下载窗口只返回到 11-26，则 11-26 的 bar 被当作当日数据并标记 `ok`；`stale_days=4` 的判定也因 11-26 距 11-27 仅 1 天而不会触发 stale。正常 prompt 行又不显示 `as_of`，模型无从察觉。
- 与项目「绝不编造目标日数据」的红线存在张力：这不是编造数值，但属于**把非目标日数据呈现为目标日数据**。
- 修复建议：日线复盘要求 `as_of == target`，否则降级为 `not_supported/stale`；若业务上允许 fallback 到上一交易日，则**必须**在 prompt 行显示 `as of YYYY-MM-DD`，并以 `as_of != target` 判定 stale。补周末/节假日/DST 周边/「仅目标日前一根 bar」测试。

**M-2｜读取了未注册的配置属性 `us_market_review_fetch_timeout_seconds`**
- 位置：`src/market_analyzer.py:751-754`
- 根因：该属性在 `Config`、`.env.example`、`config_registry.py`、文档中**均无定义**（全仓库仅两处引用：此处 + 测试 mock）。生产环境会静默走 `getattr` 默认值 15.0；而测试里 `analyzer.config.us_market_review_fetch_timeout_seconds = 15.0` 制造了一条**生产不可配置**的路径，形成测试与生产的语义偏差。
- 修复建议：二选一——删除该 `getattr`，明确使用固定内部预算常量；或正式将其加入 `Config` + 配置注册表 + `.env.example` + 文档，并定义 0/空值/非法值语义。

### Low

**L-1｜非数值 timeout 字符串的错误边界被改变**
- 位置：`src/analyzer.py:3988-3989`
- 根因：新代码 `float(requested_timeout)` 在 fallback 循环**外**执行。改动前是 `if requested_timeout not in (None, ""): call_kwargs["timeout"] = requested_timeout`——**非空非数值字符串**会原样透传给 LiteLLM 走既有失败处理并进入 fallback；改动后则直接抛 `ValueError` 中断整条链。
- 已核实：`None` 与 `""` 在新旧代码下行为一致（均跳过预算计算），**不受影响**；负数与 `0` 会因 `> 0` 判断而跳过链上限，也与旧行为一致。**唯一差异是非空非数值字符串**。
- 修复建议：循环前一次性 `try/except` 解析 timeout，非法值时保持旧透传行为（或统一转成项目标准配置错误）。补 `None/""/0/负数/数值字符串/非法字符串` 六组边界测试（当前仅覆盖「未传 timeout」与「预算耗尽」）。

### 测试有效性缺口（横切）

- **锁测试**仅在**同一 Python 进程**内验证内存集合，无法发现 H-1 的跨进程不互斥——这是本次最需要补的测试类型（`multiprocessing` 真实并发）。
- **采集测试**验证了「排除晚于目标日」，但未验证 M-1（「仅有目标日前数据不得伪装当日」），也未验证 H-2 的真实 I/O timeout。
- **HomePage 测试**只覆盖立即完成的 happy path，未覆盖 H-3 的重叠轮询、延迟响应、组件卸载。
- **analyzer 预算测试**未覆盖 L-1 的非法 timeout 边界。

### 已复核为「无问题」的项

- `src/analyzer.py` 累计预算主逻辑正确：`remaining` 计算后立即判 `<= 0` 并 `break`，不会因浮点误差提前放弃（只有真正耗尽才 break）；`timeout` 未配置时完全跳过预算逻辑，与改动前字节级一致。
- `market_review_lock.py` 的 in-process 集合竞态本身无问题：`_market_review_running_keys` 的检查与写入都在 `threading.Lock` 内完成；全局键检查已修正为 `any(key in running_keys)`，`both` 与 `cn/us` 在**单进程内**双向互斥正确。
- `us_market_review_fetcher.py` 的 fail-open 完整：单符号异常被 `except Exception` 隔离（`logger.debug`），不影响其余符号；`NaN/inf/<=0` 有显式过滤；未关闭资源问题。
- 无凭据泄露：token 全走环境变量，`.env` 被 `.gitignore` 排除。

### 建议施工顺序

H-1（跨进程锁协议，涉及 CLI/Bot 契约）→ H-2（yfinance timeout）→ H-3（前端串行轮询）→ M-1（目标日严格对齐，触及「不编造」红线，需与用户确认是否允许上一交易日 fallback）→ M-2/L-1（配置与边界清理）。每项均需补对应回归测试后再关闭。

### 修复状态（2026-11-30 23:3x）

| 项 | 状态 | commit | 验证 |
|---|---|---|---|
| H-1 | ✅ 已修 | `6148921` + `04fbdf6` | 新增 5 项**真实子进程**测试（cn↔us 并行 / both↔cn 双向阻塞 / 释放后可复用）；旧实现下其中 2 项确认失败，证明测试有效、bug 真实。main.py/bot 两个入口已传有效 region |
| H-2 | ✅ 已修 | `c3c8213` | remaining 传入 `yf.download(timeout=)`（实测 yfinance 1.8.0 支持）+ bounded requests session；超时单独归类 `error=timeout`；4 项新测试含「阻塞传输在预算内返回」 |
| H-3 | ✅ 已修 | `08eb8d1` | setInterval→串行 setTimeout + `{taskId,generation}` slot + unmount ref；2 项新 fake-timer 测试，旧实现在「卸载后泄漏」用例上泄漏 6 次 getStatus，新实现 1 次 |
| M-2 | ✅ 已修 | `9dfe8ee` | 移除未注册 getattr，单一来源常量 `US_REVIEW_FETCH_TIMEOUT_SECONDS`；测试改为故意不设该属性，若实现回退读 config 即失败 |
| L-1 | ✅ 已修 | `c39691c` | 预算解析移到循环外；非法字符串=不设链上限+原值透传（旧语义），数值字符串 `"30"` 正常启用预算；2 项新测试 |
| M-1 | ✅ 已修（方案 2） | 见下次提交 | 用户选定「允许回退到上一交易日，但 prompt 每行显式标注日期」：`stale` 语义由「4 天宽限期」改为**严格 `as_of != target`**；`as_of is None` 的 bar 降级 `not_supported/undated_bar`；新增 `stale_count`，prompt 行内输出 `[as of YYYY-MM-DD, not target session]`（中文 `（⚠ 非目标日数据，截至 …）`）+ 数据边界段汇总。3 项新测试：周末回退标 stale、1 天差也标 stale（旧宽限期会漏）、正常对齐不误标 |

回归：后端 3066 passed（1 失败 `test_doctor_subprocess…zero_network_requests` 经 stash 基线对照为**既有环境问题**，非本批引入）；前端 1574 passed + tsc 干净 + bundle 已重建部署。

### DSA-27｜大盘复盘「已超时」误报 — COMPLETED（2026-12-01）

**现象**：首页点「分析 / 大盘复盘」后提示「大盘复盘已超时 任务长时间未返回最终结果」，但后端 20/20 任务实际全部 `completed`，无真实卡死。

**根因**：`apps/dsa-web/src/pages/HomePage.tsx` 的轮询预算写成 `maxAttempts=120 × intervalMs=2000 = 240s`，而一次美股复盘实测 **08:03 提交 → 08:14 完成 ≈ 11 分钟**（本地 Studio 模型单次推理 109–227s，偶有 deepseek-flash fallback）。前端在 4 分钟时单方面判定超时并停止轮询，后端仍在正常跑。

**修复**：把「固定次数上限」换成「无进展 / 硬天花板」双阈值：

| 参数 | 值 | 含义 |
|---|---|---|
| `POLL_STALL_MS` | 5 min | 连续无进展（状态不变且无新答案）才判超时 |
| `POLL_HARD_CEILING_MS` | 45 min | 绝对上限，防病历式长跑永久占 timer |
| `POLL_MAX_NETWORK_FAILURES` | 15 次 | 连续网络错误预算，与「任务失败」区分 |

配套：
- `PollSlot` 增加 `startedAt` / `lastProgressAt` / `networkFailures`；`stopMarketReviewPolling` 统一走 `createPollSlot()`，槽位字段不会漏初始化。
- 只要拿到一次 `pending/processing` 响应就刷新 `lastProgressAt` —— 任务在推进就一直等，不再误报。
- `catch` 分支改为**指数退避重试**（旧代码首个异常就终止并把偶发网络错误显示成任务失败），重置 `networkFailures` 仅在拿到正常响应时发生。

**验证**：3 项新 fake-timer 测试（`HomePage.test.tsx`）
- 持续 10 分钟 `processing` 不再报超时，随后 completed 正常渲染报告（旧实现 240s 即失败）；
- 瞬时两次网络异常后可自愈并拿到报告；
- 请求挂起时不产生虚假完成态、不并发重试。
前端 72 项 HomePage 用例全绿 + `tsc -b` 干净。

全量回归（2026-12-01）：后端 9449 passed / 37 failed，前端 1577 passed。**37 项失败全部为既有环境问题**，已用 `git stash` 基线对照确认：
- `test_system_config_service.py`（27，全量跑时）单跑 4 项同样失败 → 本机 `.env` 存在真实 LLM 渠道配置，测试隔离不足；
- `test_runtime_scheduler_service` / `test_generation_backend_status_service` / `test_market_review_structured_fields` / `test_doctor_cli` → stash 基线上同样失败；
- `test_system_config_api` / `test_market_analyzer_generate_text` / `test_fetcher_source_optimization` → 单独运行全部通过，属测试执行顺序污染。


### DSA-28｜数据上下文状态标签错位（美股/ETF 全被误标「降级」）— COMPLETED（2026-12-02）

**现象**：首页「数据上下文」面板对美股/ETF 显示「行情=降级」「技术=部分可用」「筹码=缺失」，
质量分只有 79/100；而同样分析 A 股（600519）显示「行情=可用」，看起来像美股数据源坏了。

**根因（3 处，全部是标签写错，不是数据问题）**：

| # | 位置 | 问题 |
|---|---|---|
| 1 | `data_provider/yfinance_fetcher.py:811,1015` | yfinance 的**取数成功路径**写成了 `source=RealtimeSource.FALLBACK`。yfinance 是美股/港股/日韩台主源，成功时本该有自己的标签；反倒真正兜底的 Stooq（`:709`）标的是 `STOOQ`。结果每一份美股/ETF 报告的行情块恒为 `fallback`(65 分)，并被 UI 显示成「降级」。 |
| 2 | `src/core/pipeline.py`（筹码能力） | `chip_not_supported` 标记**从未被任何代码设置**（只有测试里手工构造），所以美股/ETF 明明「天然没有筹码数据」，却被统一标成「缺失」——报告里显示「筹码数据未进入本次分析」，看起来像故障。 |
| 3 | `src/core/pipeline.py` + `src/services/analysis_context_builder.py` | 实时报价覆盖日线时**无条件**设 `is_estimated=True`，而 builder 又把「仅凭 `data_source` 以 `realtime:` 开头」当作降级依据。盘后场景下实时源取到的**就是当日真实收盘**（与日线同口径），却被当成「估算」→ 技术块降为 partial。 |

**修复**：
1. `RealtimeSource` 新增 `YFINANCE` / `FINNHUB` / `ALPHAVANTAGE` 三个专属标签；
   yfinance、Finnhub、Alpha Vantage 的成功路径不再占用 `FALLBACK`。
2. `data_provider/base.py` 新增 `supports_chip_distribution(code)` 能力矩阵
   （美股/港股/日韩台/A股 ETF/美股指数 → 不支持）；pipeline 在构造 artifacts 时写入
   `chip_not_supported`，区分「本来就没有」与「抓取失败」。
3. pipeline 只在**日线日期早于当前交易时段**（真·盘中未收盘）时才标 `is_estimated`；
   builder 改为以 `is_partial_bar` / `is_estimated` / `estimated_fields` 判定是否降级，
   不再单凭 `data_source="realtime:..."` 就降级。

**效果（美股盘后场景）**：质量分 **79 → 98**
行情 `fallback → available`｜技术 `partial → available`｜筹码 `missing → not_supported`

盘中估算场景仍正确保留 `technical=partial`，未放松真正的降级信号。

**验证**：新增 `tests/test_context_status_labels.py`（20 项，含源码级守卫），
更新 2 项锁住旧 bug 的契约断言；后端全量 9467 passed / 37 failed（37 项经
stash 基线对照全部为既有环境问题，非本批引入）。

### DSA-30｜自选股定时分析上线 + P1-1/P1-2 收尾 — COMPLETED（2026-12-03）

**定时分析上线（配置，未入 git）**：WebUI 内置 runtime scheduler 接管，
`.env` 设 `SCHEDULE_ENABLED=true`、`SCHEDULE_TIMES=08:00,20:00`、
`SCHEDULE_RUN_IMMEDIATELY=false`；分析对象为首页 watchlist（`STOCK_LIST`，
每次运行热加载），非富途分组。经 `PUT /api/v1/system/config` 热启用并
`reconcile_from_config`，`GET /scheduler/status` 确认 `enabled=true`、
双时间点、`next_run` 正确。端到端实跑：9 股 + 大盘复盘入库，Telegram
日志 11 条 sent/dispatch succeeded；`test-channel` 2230ms 通过。
非交易日由 `trading_calendar` 周末全市场 `is_session=False` → `should_skip_all`
静默跳过（fail-open：日历不可用时照跑）。

**P1-1｜报告显示两处修复**
- 现象：美股报告出现 `量比 None (缩量) | 换手率 None%`，以及 `73.83 元` 币种错位。
- 根因 1（None 泄漏）：LLM 对缺数据字段显式回传 JSON `null`（键存在），而渲染层
  `d.get(key, 'N/A')` 只在**键缺失**时兜底 → 字面量 "None" 进报告。注意 pipeline
  早已剔除 `enhanced['realtime']` 的 None（`pipeline.py:1332`），故表格行本来是 N/A；
  泄漏点在 `notification.py:1535-1536` 渲染 LLM 结构化 `dashboard` 的位置。
- 修复 1：`src/analyzer.py` 新增 `_replace_none_leaves()`，在 `_parse_response`
  dashboard 入库前把标量 None 叶子归一为 `N/A`（既有占位语义，
  `is_chip_placeholder_value('N/A')=True` 故 fill/判定链不变）；**容器键与
  chip reason 键保持 None**（`or {}` 防御依赖 None，且
  `is_chip_structure_unavailable` 用 `str(raw or "")` 判空，写 "N/A" 会反转判定）。
- 根因 2（币种）：`XX元` 示例与价格/金额单位硬编码人民币，美股/港股报告币种错误。
- 修复 2：`src/market_context.py` 新增 `get_price_unit()` / `get_currency_iso()`
  （cn/hk/us/jp/kr/tw → 元/港元/美元/日元/韩元/新台币，zh 后缀与
  `notification._CURRENCY_SUFFIX` 同词表；en/ko 返回空串，维持无单位惯例）；
  `_get_analysis_system_prompt` 仅对非人民币市场把 zh 模板 `XX元` 替换为
  `XX{单位}`（A 股字节级不变）；`_format_prompt` 表格与 `_format_amount` 传入币种。

**P1-2｜两项既有测试失败修复（可提上游 PR）**
- `test_stop_terminates_descendant_in_a_nested_process_group`：
  `_posix_descendant_process_ids` 用单次 `ps -axo pid=,ppid=` dump 枚举后代，而
  `ps` 是 setuid 二进制、在加固/沙箱环境被拦截 → 枚举静默退化为空集 →
  嵌套 session 的后代存活 → `os.kill(child,0)` 不抛 `ProcessLookupError`。
  改为迭代 `pgrep -P` BFS（保留 `ps` 为快路径、`pgrep` 兜底）。
- `test_deeply_nested_appendix_json_keeps_markdown_body`：原用「真实 5000 层嵌套
  JSON」触发 RecursionError，但 CPython 3.13 起 C 加速 json 扫描器在默认递归限制
  下能吃下数千层 → 不再抛错 → `data is None` 断言失败（阈值随解释器构建而变，
  上游 CI 亦然）。改为 mock `json.loads` 抛 RecursionError 做确定性 fail-open 覆盖，
  并新增一条「真实深嵌套无论抛不抛都不丢正文」的用例。

**验证**：新增 `tests/test_report_currency_and_none.py`（14 项）；
analyzer/notification 相关 330 passed；`test_runtime_scheduler_service` +
`test_market_review_structured_fields` 目标项全绿；全量后端见下方最终统计。

### 遗留观察项
- DSA-04 行情源限流降级：持续观察，无待办动作。
- DSA-11 回测时间泄漏核验：独立 P2 任务（见 §5 活跃清单），非本次范围。
- 上游 PR：两项测试修复（P1-2）已在本仓库 main 提交；另在基于
  `ZhuLinsen/daily_stock_analysis@main` 的 worktree 上重放并验证（原代码
  2 failed → 修复后 7 passed），以 `format-patch` 导出到 `upstream-pr/`
  （目录已 gitignore）：`0001-fix-scheduler-enumerate-descendants-via-pgrep-BFS-wh.patch`、
  `0002-test-market-review-make-the-RecursionError-appendix-.patch`。
  未直接推分支的原因：本 fork 为 squash 初始化，与上游历史无共同祖先，
  推分支需全量重传上游历史；用户可在任意上游 clone 中
  `git checkout -b fix-two-flaky-tests upstream/main && git am upstream-pr/*.patch`
  后直接开 PR（gh 本机不可用，PR 需手动创建）。
- 第 3 项 dedup 隔离修复（test_schedule_startup_dedup setUp 净化泄漏键）
  仅随 main，不提上游：触发条件依赖「开发者本机 .env 开启调度」的
  fork 场景，上游 CI 环境不会命中。

