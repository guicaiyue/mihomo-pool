# item 221：节点页延迟测试体验（并行数 / 实时重排 / 加载态与动画 / 序号 / 滚动跟随）

## 加载记录
已加载：mihomopool-dev → pipeline-dev → leader → neat-freak

## 目标（以 item 221 description 为准）
- 设置新增「测速并行数」`test_parallel`（默认 8，范围 1-64），持久化与接口校验。
- 点击「测速全部」立即进入测试态；按当前表格从上到下（可见行）入队，真实并发不超过配置并行数，N=1 严格串行；每行开始测时延迟格显示加载 spinner + 测速中，不等全部返回。
- 实时重排：有数值延迟按延迟升序在前 → 未测/在测按队列顺序 → 超时/失败末尾并保留原因；单节点测速同效；完成后保持顺序不闪回。
- 行重排平滑动画（FLIP/类名钩子，不整表 innerHTML 重绘），尊重 prefers-reduced-motion；节点列前新增「序号」列（1-based，别名展开行不占序号，colspan 同步）。
- 表格滚动容器跟随在测节点，只滚容器不滚整页；用户手动滚动后暂停跟随，下次测速/新一轮恢复。
- 后端方案选 (b)：调整 scoped single-flight 为受控并发 scoped 请求（不同行/节点不互 409；同一范围共享；全量与任何 scoped 仍 409；并发上限默认取 `test_parallel`，超出排队，超时 409）；前端按 `test_parallel` 限流并发发送单行/小批 diff 请求；测速后由前端按需调用 `analyze_only` 触发新增延迟节点的 IPQ/地理分析（全量 `{}` 仍走 group_delay + check_ip_quality 兼容旧路径）。
- 契约/文档：`docs/API_CONTRACT.md`（settings 12 键、`analyze_only` 说明）、`docs/STATE_MIGRATION_MATRIX.md`（settings 12 键）、`docs/PR_PLAN.md` 如有。

## 影响面清单 + 负例测试（先红后绿）
| # | 影响面 | 受影响的接口/字段/聚合/文案/刷新路径 | 状态/落盘/迁移 | 计数/不变量 | 调用方/消费者 | 失败/空/缺字段/恢复 | 负例测试（先红→后绿） |
|---|---|---|---|---|---|---|---|
| 1 | 后端设置 `test_parallel` | `DEFAULT_SETTINGS`、`POST/GET /api/v1/settings`（12 键）、`runtime/settings.json`；无新路由（路由计数 35/36 不变） | `settings.json` 新键默认 8；旧文件缺键按默认；非法值 409 错误可读、不落盘不改内存 | 默认 8；范围 1-64；重启/重载保留 | 设置页、节点页并发上限、契约快照、`STATE_MIGRATION_MATRIX` | 非整数/0/65/负数/bool/空字符串拒绝且无副作用；缺失文件回默认 | `TestSettings.test_test_parallel_default_validation_and_persist`：默认值/非法拒绝不落盘/落盘后重读保留；API 侧 `TestNodeTestParallelApi.test_settings_get_and_invalid_test_parallel` |
| 2 | 后端受控并发与 scoped 测速 | `Pool.refresh_delays` single-flight 语义、`POST /api/v1/nodes/test`（node/nodes/analyze_only）、`last_test_counts`、`chains`、`ipq` | `last_delays.json` 持久化路径不变；测速内存态退出清理，无模块级线程 | 任一时刻 scoped 在途 ≤ `test_parallel`；N=1 串行；同 key 共享；全量 vs scoped 409；`count=len(delays)`、`measured/usable` 口径不变 | `_auto_loop` 自动全量、单节点按钮、testAll、链式配置守卫 `set_node_chain`、依赖 `_measure_inflight` 的冲突检查 | 部分节点失败不影响其他；服务端失败行标失败且可重试；全量/自动冲突 409 可读；`_measure_inflight` 清空恢复 | `TestNodeTestConcurrency.test_scoped_measures_run_concurrently_up_to_test_parallel`、`test_test_parallel_one_is_strictly_serial`、`test_scoped_conflicts_and_recovery_are_clear`、`test_analyze_only_does_not_remeasure_or_touch_purity_ledger`；API `TestNodeTestParallelApi.test_nodes_test_analyze_only_scopes_ipq_without_measuring` |
| 3 | 前端设置与表头/序号/渲染 | `#s-par`、保存/回填、`#nodes-head` 新增序号首列、`#nodes-body` 行级渲染、`renderNodesHead`、空/错误/别名行 colspan（7 列，别名展开 1+6） | 无状态文件（纯前端）；行 key 稳定避免重排重建 | 序号 1-based 随显示顺序；别名展开行不占序号；所有 colspan 与 7 列一致 | `loadNodes`、`toggleNode`、`testNodeRow`、`openNodeChain`、`panel-nodes-smoke.mjs`、`test_panel_js.py` 旧断言 | 空列表/加载/错误行 colspan=7；缺字段不写 0；禁用行不显示加载态 | `TestNodeTestUx.test_settings_and_header_seq`、更新后的旧断言（表头 7 列）与 `tools/panel-nodes-smoke.mjs`（别名 colspan=6 / 空行 colspan=7 / 序号） |
| 4 | 前端队列/并发/实时重排/状态机 | `testAll`、`runNodeTest`、`testNodeRow`、`testNodeChain`、`NODE_ROWS` 顺序、`status/延迟` 格状态、进度文案、摘要 toast | 测试态内存 `NTEST_STATE`、完成后 `NODE_TEST_ORDER_LOCK`；刷新 `loadNodes` 不冲掉测试态/不闪回 | 队列=当前可见行从上到下排除禁用；总行数/节点数=入队实际；在途≤N；成功升序→待测/在测→超时/失败末尾；摘要数字=会话实际，不编数 | 概览/节点页两个 testAll 按钮、`runNodeTest` 既有 toast/链式路径回执、`changeToastText`、`refresh()`/`loadNodes()` | 冲突/重复点击/请求失败可读原因并恢复按钮与行；空表不编数；合并行按组内最优；链式失败末尾且原因可见；刷新期间 spinner 不重启 | `TestNodeTestUx.test_test_all_queue_parallel_and_order`、`test_single_node_reorder_and_refresh_keeps_order`、`tools/panel-nodes-smoke.mjs` 的 testAll/runNodeTest/冲突集成断言 |
| 5 | 动画与滚动跟随 | CSS `.spinner`/`.node-row` 过渡/`prefers-reduced-motion`；`scrollFollow` 与手动滚动暂停 | 无 | 不整表 innerHTML；spinner 不重生；只滚 `.tbl.scroll`；reduced-motion 降级保留文字 | `tools/ui-audit.mjs`、`tools/contrast-check.mjs`、`tools/panel-nodes-smoke.mjs`、真机窄屏 | 无 matchMedia/无 getBoundingClientRect 时安全降级；滚动结束不回顶 | `TestNodeTestUx.test_animation_hooks_and_reduced_motion`、`test_scroll_follow_only_container_and_pauses`、`panel-nodes-smoke.mjs` 行级渲染/动画/滚动断言 |

### 四类边界（存量守卫 + 本批不变量回归）
1. **历史恢复**：`/api/v1/history/restore` 后 sources/source.yaml/运行时节点数一致且 reload 成功；负例含失败回滚/无效缺失文件 —— 既有 `tests/test_api.py::TestHistoryRestore...`（1547/1603/1618/1626 行等）与 `tests/test_mgr.py` 恢复用例；本批不改恢复路径，门禁现跑验证仍绿。
2. **`ipq_enabled=0` 纯度账本**：地理刷新/来源刷新自动分析只更新 geo/ip，不改 `node_quality[*].info_ts`、顶层 `last_ok_ts`/纯度 health；旧记录缺 `info_ts` 按 `ts` 语义保留 —— 既有 `tests/test_mgr.py::TestNodeGeoDecoupled`、`TestIpqHealth`、`tests/test_api.py::test_sources_refresh_route_and_view_keep_per_source_diff_analysis`；本批新增 `analyze_only` 只调用 `check_ip_quality(scope=...)` 不改纯度账本，并新增负例断言。
3. **按来源 `diff.analysis`**：多来源同批刷新各自只统计自身新增，顶层为各来源之和，部分失败按来源归属 —— 既有 `tests/test_mgr.py` 10340+ 与 `tests/test_api.py` 644+；本批不触碰来源刷新路径，门禁回归。
4. **cron 可调度性**：`0 0 31 2 *` 等在 `normalize_cron`/`parse_cron` 与 import_url、sources/cron、set_source_cron 必须 400/拒绝不落盘 —— 既有 `tests/test_mgr.py::TestCronExpression` / `TestSourceScheduleAndScheduler`、`tests/test_api.py` 1810+；本批不触碰 cron 路径，门禁回归。

## todo
- [x] 0. 先写负例测试并确认修复前红（见下「负例红 → 绿证据」1、2）。
- [x] 1. 后端：`test_parallel` 设置默认/校验/持久化/文档/契约快照。
- [x] 2. 后端：受控并发 scoped 测速、冲突语义、`analyze_only` IPQ 分析。
- [x] 3. 前端：设置输入回填保存、序号列/7 列 colspan、稳定 key 行级渲染。
- [x] 4. 前端：testAll 队列/真实并发/加载态/实时重排/摘要/冲突恢复/刷新保序。
- [x] 5. 前端：单节点同效、FLIP/入场动画、spinner、reduced-motion、滚动跟随与暂停。
- [x] 6. 更新 smoke/旧断言、ui-audit/contrast 通过、门禁三条 + smoke 连跑、四类边界回归。
- [x] 7. neat-freak 收尾：文档/进度与代码对齐、工作区残留清理。

## 验证记录（2026-12-17，基线 `origin/master` `59c8c02`，分支 `feat/item-221-node-test-ux`）

### 负例红 → 绿证据

1. **新增 12 条后端/前端负例在基线（修复前）全红**
   - 红：在 `master`（`59c8c02`）临时 worktree 跑新增用例（日志 `runs/7555-1/tmp/red-base.out`）：
     `cd <baseline-worktree> && .venv/bin/python -m unittest tests.test_panel_js.TestNodeTestUx tests.test_mgr.TestSettings.test_test_parallel_default_validation_and_persist tests.test_mgr.TestNodeTestConcurrency tests.test_api.TestNodeTestParallelApi`
     → `Ran 12 tests in 1.203s` / `FAILED (failures=8, errors=4)`；失败为 `KeyError: 'test_parallel'`、`AttributeError: 'Pool' object has no attribute 'analyze_delays'`、并发 scoped 互 409、旧表头 6 列、无 spinner/序号/滚动/队列逻辑等。
   - 绿（实现后）：`.venv/bin/python -m unittest tests.test_panel_js.TestNodeTestUx tests.test_mgr.TestSettings.test_test_parallel_default_validation_and_persist tests.test_mgr.TestNodeTestConcurrency tests.test_api.TestNodeTestParallelApi tests.test_mgr.TestNodeGeoDecoupled.test_analyze_delays_scope_keeps_purity_ledger_and_old_info_ts_when_off -q` → `Ran 14 tests ... OK`（连原有 1 条 geo 边界用例；新增 13 条全绿）。
2. **面板 smoke（队列/并发/重排/单节点/冲突/动画）红 → 绿**
   - 红（基线 `index.html`）：`node tools/panel-nodes-smoke.mjs` → `AssertionError: missing colspan="6" in rendered rows`（退出码 1；日志 `runs/7555-1/tmp/red-smoke.out`）。
   - 绿（实现后）：同命令 → `panel-nodes-smoke: OK` + `testAll OK · 并行 2 / 队列顺序 / 加载态 / 重排 / 摘要 / 按需分析` + `runNodeTest OK · 单节点加载态 / 实时重排 / 刷新保序` + `conflict OK · 冲突原因可读 / 按钮与行状态恢复`；连跑 3 次均退出码 0（日志 `runs/7555-1/tmp/smoke-1..3.out`）。
3. **后端 scoped 并发（假 controller 统计最大同时在途）**：`TestNodeTestConcurrency.test_scoped_measures_run_concurrently_up_to_test_parallel` → `max_active == 2`（N=2 时 5 个节点 5 次逐节点探测最大在途严格 2），`test_test_parallel_one_is_strictly_serial` → `max_active == 1`；`test_scoped_conflicts_and_recovery_are_clear` → 全量/改链式冲突 409、结束后 `_measure_inflight == {}` 可恢复；`TestNodeTestParallelApi.test_nodes_test_analyze_only_scopes_ipq_without_measuring` → `analyze_only` 不重测延迟、只分析传入节点、缺 node/nodes 400。
4. **`ipq_enabled=0` 纯度账本本批新增负例**：`TestNodeGeoDecoupled.test_analyze_delays_scope_keeps_purity_ledger_and_old_info_ts_when_off` → `analyze_delays(["n1"])` 后旧 `info_ts` / `score` / 顶层 `last_ok_ts/last_status/last_run/failures` 均不变，`OK`。

### 四类边界（存量守卫回归，本批改动后现跑）

- 历史恢复（3 条）：`.venv/bin/python -m unittest tests.test_api.TestApi.test_history_restore_success_keeps_sources_files_runtime_and_view_in_sync tests.test_api.TestApi.test_history_restore_invalid_and_reload_failure_roll_back tests.test_api.TestApi.test_history_restore_missing -q` → `Ran 3 tests ... OK`。
- `ipq_enabled=0` 纯度账本（3 条 + 本批新增 1 条）：`tests.test_mgr.TestNodeGeoDecoupled.test_geo_refresh_keeps_old_purity_freshness`、`test_geo_refresh_does_not_touch_purity_health_ledger`、`test_refresh_delays_runs_geo_even_when_purity_off` → `Ran 3 tests ... OK`；新增 `test_analyze_delays_scope_keeps_purity_ledger_and_old_info_ts_when_off` → `OK`。
- 按来源 `diff.analysis`（3 条）：`tests.test_api.TestApi.test_sources_refresh_route_and_view_keep_per_source_diff_analysis`、`tests.test_mgr.TestSourceScheduleAndScheduler.test_multi_source_refresh_analysis_is_per_source_and_top_is_aggregate`、`test_new_node_analysis_failure_is_visible_not_fabricated` → `Ran 3 tests ... OK`。
- cron 可调度性（9 条）：`tests.test_mgr.TestCronExpression`、`TestSourceScheduleAndScheduler.test_set_source_cron_rejects_never_matching_without_disk_change`、`tests.test_api.TestApi.test_cron_route_impossible_expressions_400_and_no_mutation`、`test_import_url_impossible_cron_400_without_fetch`、`test_import_url_impossible_cron_keeps_existing_sources` → `Ran 9 tests ... OK`。

### 最终门禁（仓库根 `pipeline.conf` 的 `gate`，现跑）

- `.venv/bin/python tests/run_all.py` → `Ran 973 tests in 84.404s` / `OK` / `mihomo-pool tests: 973/973 passed`（0 skip，15 模块；基线 960，新增 13 条）
- `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域` / `ui-audit: OK`
- `node tools/contrast-check.mjs` → `42/42 过 4.5:1`
- 三条一起墙钟 `85s`，退出码 0（日志 `runs/7555-1/tmp/final-gate.out`）
- `node tools/panel-nodes-smoke.mjs` 连跑 3 次全绿（含 testAll 并行/队列/加载/重排/摘要/按需分析、单节点、冲突恢复）
- 文档守卫随门禁通过：README / API_CONTRACT / STATE_MIGRATION_MATRIX / TEST_PLAN / 本 plan 已同步；契约快照新增 `settings.test_parallel`。

### 改动清单

- 后端：`mihomo_mgr.py`（`DEFAULT_SETTINGS.test_parallel=8`、设置校验/落盘、`refresh_delays` 受控并发 scoped + 同范围共享 + 全量互斥、`analyze_delays(scope)`）；`server.py`（`nodes/test` 支持 `analyze_only`，返回 `scope/ipq/analyzed`）。
- 前端：`index.html`（设置页 `#s-par` 回填/保存；节点页序号首列与 7 列 colspan；`NTEST_*` 状态机、行级 DOM 更新/稳定 key/FLIP 类名、spinner、队列按 `test_parallel` 真实并发、实时重排、摘要/冲突恢复/刷新保序、滚动跟随与手动暂停、单节点同效；别名行不回 `.innerHTML` 整表）；`static/app.css`（spinner/行过渡/入场动画/减弱动效降级，圆角字号令牌无新增颜色）。
- 测试/工具：`tests/test_mgr.py`（+6）、`tests/test_api.py`（+2）、`tests/test_panel_js.py`（+5 与表头 7 列更新）、`tests/fixtures/api_contract_snapshot.json`（+`test_parallel`）、`tools/panel-nodes-smoke.mjs`（最小 DOM 升级 + 7 列/序号/colspan + testAll/runNodeTest/冲突集成）。
- 文档：`docs/plan/item221-node-test-ux.md`（本文件）、`README.md`、`docs/API_CONTRACT.md`、`docs/STATE_MIGRATION_MATRIX.md`、`docs/TEST_PLAN.md`。
- 范围/回滚：只改仓库内可逆代码/tests/docs/静态资源；不碰 `runtime/config.yaml`、`configs/source.yaml`、`runtime/`、`configs/`、`bin/`、`.env`、`.local/`、部署件、生产/NAS/危险区；不 tag、不发布。回滚 = revert 本分支提交（无生产数据/状态文件迁移）。
- 自主执行依据：`docs/APPROVAL_MATRIX.md` §1「仓库内可逆 PR 自主」；item 221 任务书（`scratch/item221-node-test-ux-spec.md` 与 description）已授权本项开发。

### 事实面核对（neat-freak）

- 代码：`verified-current`（实现 + 门禁 + smoke 现跑）。
- 运行态：`not-applicable`（开发轮不部署/不碰生产；上线验收属检查/合并/发布轮）。
- 文档：`changed-and-verified`（README/API_CONTRACT/STATE_MIGRATION_MATRIX/TEST_PLAN/plan 与代码一致）。
- 规则：`verified-current`（`.dsh/skills/mihomopool-dev/SKILL.md` 必填项齐；未改共享规则/母本）。
- 记忆：`not-applicable`（`pipeline.conf` 无 `memory` 项，本轮未接 Horon）。
- 工作区：`changed-and-verified`（只保留本事项修改；无临时 worktree/脚本/生成物进入提交；`git worktree list` 清理）。
