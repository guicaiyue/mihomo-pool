# item 228：单节点测速后其它节点延迟可见性

## 加载记录

- mihomopool-dev → pipeline-dev → leader（分析前）→ neat-freak（交棒前）

> 回执「已加载：…」与本行逐项一致。

## 基线（2026-12-17，基线 `485ca5b`）

- 分支：`fix/item-228-scoped-delay-visibility`（从 `485ca5b0214a1987783bb406ede78550ae6c4b62` 切出，只推 `origin`，不推 `master`/`upstream`；item 226 尚未合并，按任务书基于 485ca5b 开工）。
- 基线量测（`python3 tools/baseline_stats.py`）：`test_mgr.py: 493`、`test_panel_js.py: 117`、`total def test_: 979`、`modules: 15`。
- 根因：`_visible_delays_with_ts()` 在 ttl 内只要 `cache.fresh()` 非空就只返回 fresh 子集；scoped 测速只写目标节点的 cache，其他节点虽然在 `cache._d` 与 `last_delays` 里也被 fresh 分支丢掉。重启后 cache 为空时 scoped 只写目标节点，`fresh` 非空同样抢先于 last_delays。前端 `NTEST_STATE` 在测速完成后长期保留覆盖行，后续 `/api/v1/nodes` 刷新也看不到服务端新值。

## 用户目标与方案

目标：单节点测速后，其它节点延迟保持可见（约 30 秒后、刷新页面、重启服务后都保持）；超时仍按已测超时显示；全量测速仍整批替换；删除/禁用/链式清除继续生效；前端完成后释放会话覆盖但保留最终顺序，刷新失败保留本地结果，进行中刷新不冲掉加载态。

方案（一段话）：后端 `_visible_delays_with_ts()` 改为 `last_delays` 为底、`cache.all()` 覆盖同名条目（含 `None` 超时值；`cache` 有数据时时刻仍取 `cache.newest_ts()` 代表最新一批，`cache` 为空退回 `last_delays_ts`），全量测速清掉旧 cache 后整批写入，链式清除同步清 cache；前端新增 `releaseFinishedNodeTestState()`，仅在测速完成且 `/api/v1/nodes` 成功取数后清掉已完成状态条目，保留 `NODE_TEST_ORDER_LOCK` 与 `NODE_TEST_FINAL_KEYS`，失败时不清理。

## 影响面清单（开工前，逐项列）

| # | 影响面 | 接口/字段/聚合数/文案/刷新路径 | 状态文件与落盘/迁移 | 计数/不变量 | 调用方/消费者 | 失败/空/缺字段/未知/恢复路径 | 对应负例测试（修复前红 → 修复后绿） |
| --- | --- | --- | --- | --- | --- | --- | --- |
| ① | 后端可见延迟聚合与测速刷新 | 不改任何路由/返回字段/回执形状/文案；`/api/v1/nodes`、`/api/v1/sources`、`/api/v1/portentries`、`/api/v1/status`（`cache_*`）、`/api/v1/zones`、`/api/v1/chains/*` 与 reload 回执读同一份 `_visible_delays_with_ts`；`delays_ts`/`delays_age_s` 口径：cache 非空取 `cache.newest_ts()`，否则 `last_delays_ts` | `runtime/last_delays.json` 格式不变（名字→延迟，`"x"`=超时），写盘时机不变（测速成功同锁内保存，写失败仍由 `_persist_state` 记录，重启退回上一份）；全量测速清空进程内 `DelayCache` 后整批写入；链式清除同时从 `cache` 与 `last_delays` 删除受影响节点 | 可见延迟 = `last_delays` ∪ `cache.all()`，同名以 `cache` 为准；scoped 不清其它节点；全量替换整批（旧 cache 旧节点不残留）；`None`/`"x"` 仍 `tested:true`、`availability:timeout`；删除/链式清除后不再可见；无数据不编时间戳 | 节点页、来源页、端口条目/链式提示、概览缓存卡、分区表、链式推荐/实测、调度自动测速；面板 `nodesAgeText` 读取 `delays_age_s` | cache 空→用 last_delays；last 空→用 cache；两者都空→空且不编时间；旧格式缺字段/未知值保持原宽容；scoped 超时覆盖旧整数；列表/合并行/禁用行不残留假可用 | `TestScopedDelayVisibility` 6 条（见下），修复前关键断言红 |
| ② | 前端测速会话覆盖释放 | `index.html`：`runNodeTest` / `testAll` 完成后仅当 `/api/v1/nodes` 取数成功，清理已完成 `NTEST_STATE` 条目并重渲染服务端值；保留 `NODE_TEST_ORDER_LOCK=true` 与 `NODE_TEST_FINAL_KEYS`；不改列头/文案/接口；`analyze_only` 链路仍先按需分析再刷新 | 不涉及状态文件；浏览器内存 `NTEST_STATE`/`NODE_TEST_FINAL_KEYS` | 测速中/排队状态不被刷新清掉；完成后服务端新值覆盖本地临时值；顺序锁保持不闪回；取数失败保留本地结果；单节点与测速全部都适用；不删弱 item 221 并行/加载态/动画/序号/滚动测试 | 节点页 `renderNodesTable`、`renderNodeTestView`、`loadNodes`、`runNodeTest`、`testAll` | `/api/v1/nodes` 失败时保留已完成结果与状态；进行中 `loadNodes` 不清 state；新测速开始不清旧完成态（只清非 testing/queued）；`analyze_only` 失败仍触发刷新且不阻塞清理 | `TestNodeTestUx.test_finished_state_releases_after_successful_refresh`；`tools/panel-nodes-smoke.mjs` 新增完成后释放/后续刷新/保序/失败保留/进行中钩子场景 |
| ③ | 四类边界① 历史恢复同步 | `/api/v1/history/restore` 成功后新来源/来源文件/`source.yaml`/运行时节点数与 `sources_view` 一致且 `reload` 成功；本项不改该路由，只保留守卫并复跑 | 不新增状态迁移；恢复失败/无效/缺失文件仍回滚，不落半套 | 恢复后 `runtime_node_count == merged_total == len(nodes)`、`count_diff=0`、来源行 `node_count/loaded_count/merged_count` 一致 | 面板历史恢复、来源页、发布后核对 | 缺失文件 400/无效历史或 reload 失败 409 整体回滚 | 既有 `TestApi.test_history_restore_missing`、`test_history_restore_success_keeps_sources_files_runtime_and_view_in_sync`、`test_history_restore_invalid_and_reload_failure_roll_back` 保留复跑绿；`test_prod_postcheck.test_history_restore_sync_positive_and_half_state_negative` 保留复跑绿（修复前后均绿，属回归守卫） |
| ④ | 四类边界② `ipq_enabled=0` 纯度账本 | `check_ip_quality` / 来源刷新自动分析 / `analyze_delays` 行为不变；地理刷新只更新 geo/ip 字段，不改写 `node_quality[*].info_ts`、顶层 `last_ok_ts` 与纯度 health 账本；旧记录缺 `info_ts` 按 `ts` 语义保留 | 不新增/改写 `runtime/ipq.json` 写路径；不改纯度账本 | `ipq_enabled=0` 时纯度分/sources/score_parts 不变、旧 `info_ts` 不变、顶层 `last_ok_ts`/`failures`/`last_run`/`last_fail`/`last_skip` 原样，geo 账本正常推进；旧记录缺 `info_ts` 由 `_qscore` 按 `ts` 语义处理 | 节点页纯度/地理、来源页自动分析、自动测速、`analyze_only` | 旧账本字段缺失宽容、失败不覆盖同节点旧记录、四源失败仍可见 | 既有 `TestNodeGeoDecoupled.test_geo_refresh_keeps_old_purity_freshness`、`test_analyze_delays_scope_keeps_purity_ledger_and_old_info_ts_when_off`、`test_geo_refresh_does_not_touch_purity_health_ledger`、`TestSourceScheduleAndScheduler.test_source_refresh_auto_analysis_keeps_purity_ledger_when_ipq_disabled`、`test_prod_postcheck.test_ipq_disabled_decoupled_positive_keeps_old_purity_ledger` 保留复跑绿（修复前后均绿，属回归守卫） |
| ⑤ | 四类边界③ 多来源 `diff.analysis` | 每来源 `last_diff.analysis` 只统计自身新增，顶层为各来源之和，部分失败按来源归属；本项不改来源刷新聚合 | 不改 `configs/sources.json` / `configs/sources/**` 写路径 | 每来源 `requested == analyzed + failed`；顶层各计数 = 各来源之和；视图与接口同源 | 来源页 diff 展示、刷新回执消费者 | 缺字段/`last_diff=null` 旧记录宽容；错配归属不得通过 | 既有 `TestSourceScheduleAndScheduler.test_multi_source_refresh_analysis_is_per_source_and_top_is_aggregate`、`TestApi.test_sources_refresh_route_and_view_keep_per_source_diff_analysis`、`test_prod_postcheck.test_per_source_diff_analysis_attribution_passes` 保留复跑绿（修复前后均绿，属回归守卫） |
| ⑥ | 四类边界④ cron 可调度性 | `0 0 31 2 *` 等永不匹配表达式在 `normalize_cron`/`parse_cron`、`import_url`、`sources/cron`、`set_source_cron` 400/拒绝且不落盘、不拉取、不改原 cron | 不落盘、不改 `configs/sources.json` | 合法 cron + 数值 `next_run`；空 cron + `next_run=null`；非法/永不匹配拒绝 | 来源页 cron、导入 URL、调度器 | 永不匹配/非法 6 段/缺字段均拒绝；缺字段旧记录兼容 | 既有 `TestCronExpression`、`TestSourceScheduleAndScheduler.test_set_source_cron_rejects_never_matching_without_disk_change`、`test_add_source_rejects_unschedulable_cron_without_side_effect`、`TestApi.test_cron_route_impossible_expressions_400_and_no_mutation`、`test_import_url_impossible_cron_400_without_fetch`、`test_prod_postcheck.test_cron_schedulability_fail_closed` 保留复跑绿（修复前后均绿，属回归守卫） |
| ⑦ | 文档 / 测试计数 | `docs/TEST_PLAN.md` 计数与合计、`docs/API_CONTRACT.md`/`docs/PR_PLAN.md`/`README.md` 可见延迟口径说明同步；新增本 plan | 不改 `runtime/`、`configs/`、`bin/`、`.env`、部署件、skill、生产 | 用例只增不删、0 skip；文档计数以当轮实测为准 | 后续开发/检查/发布轮 | 文档与实现不一致由 `test_docs`/检查轮发现 | 门禁三条 + panel smoke 现跑全绿；`tests.test_docs` 通过 |
| ⑧ | 回滚与风险边界 | 回滚仅 revert 本次 commit（mgr/前端/测试/文档/plan）；不 tag、不发布 | 不改生成物 `runtime/config.yaml`、`configs/source.yaml`；不碰生产/NAS/危险区 | 回滚回到 979 条基线；行为回到旧 fresh 子集 | 发布轮/运维 | 生产复验待上线后按 item 验收 | 开发轮不改生产/部署/危险区 |

## 四类边界与本批落点

本批只改可见延迟合并与前端会话覆盖释放；四类边界全部保留既有守卫并随门禁复跑（见上表 ③-⑥）。新增负例集中在 item 228 行为本身：修复前红、修复后绿；四类边界为回归守卫（修复前后均绿，不算新增负例）。

## todo

- [x] 新建本 plan + 影响面清单/四类边界（落盘早于实现）
- [x] 新增 `TestScopedDelayVisibility` 与前端/面板 smoke 负例，先跑出修复前红并记录
- [x] 实现后端 `_visible_delays_with_ts` 合并、全量替换整批、链式清除清 cache
- [x] 实现前端完成后按成功刷新释放已完成 `NTEST_STATE`，保留顺序锁/失败保留/进行中不冲
- [x] 更新既有断言中「ttl 内缓存覆盖整批」的旧夹具假设（保留同源/时刻不编造断言）
- [x] 跑新增测试转绿 + 既有相关回归；门禁三条 + `panel-nodes-smoke` + UI 回归连跑 ≥3 次全绿
- [x] 同步 `docs/TEST_PLAN.md`、`docs/API_CONTRACT.md`、`docs/PR_PLAN.md`、`README.md`
- [x] 加载 `neat-freak` 做文档/工作区收尾，回填红绿证据与当轮门禁输出
- [x] 提交并推 `origin` 工作分支（不推 master/upstream）、开 PR，交 `mihomopool.check`

## 负例红 → 绿证据（实现后回填）

1. **修复前红**（用 `485ca5b` 基线归档 + 本分支新增测试/面板 smoke 在隔离目录跑）：
   - 命令：`.venv/bin/python -m unittest -v tests.test_mgr.TestScopedDelayVisibility`（工作目录为 `git archive 485ca5b` 解出的临时目录，仅覆盖进本分支 `tests/test_mgr.py`；日志 `runs/7597-1/tmp/red_mgr_clean.log`）
   - 输出：`Ran 6 tests` / `FAILED (failures=6)`；6 条分别因 scoped 后 b/c 变 `untested`（ttl 外、重启 cache 空、超时）、全量后 `old` 残留、纯逻辑合并只返回 `{'a': None}`、链式清除未清 cache 而复活失败。
   - 命令：`.venv/bin/python -m unittest -v tests.test_panel_js.TestNodeTestUx.test_finished_state_releases_after_successful_refresh`（同上基线目录；日志 `runs/7597-1/tmp/red_panel_clean.log`）
   - 输出：`Ran 1 test` / `FAILED (failures=1)`：`index.html 里找不到 function releaseFinishedNodeTestState`。
   - 命令：`node tools/panel-nodes-smoke.mjs`（同上基线目录；日志 `runs/7597-1/tmp/red_smoke_clean.log`）
   - 输出：退出码 1：`Error: 测速全部完成后按成功刷新释放已完成会话覆盖`（smoke 等不到 `NTEST_STATE` 清空）。
2. **修复后绿**：
   - `.venv/bin/python -m unittest -v tests.test_mgr.TestScopedDelayVisibility` → `Ran 6 tests in 0.116s` / `OK`（日志 `runs/7597-1/tmp/green_mgr.log`）。
   - `.venv/bin/python -m unittest -v tests.test_panel_js.TestNodeTestUx` → `Ran 6 tests in 0.059s` / `OK`（日志 `runs/7597-1/tmp/green_panel.log`；含 item 221 既有 5 条，一条未删/未放宽）。
   - `node tools/panel-nodes-smoke.mjs` → 退出码 0，输出含 `testAll OK`、`runNodeTest OK`、`release OK · 完成后释放 / 后续刷新可见 / 顺序锁 / 失败保留 / 进行中不冲`、`conflict OK`（日志 `runs/7597-1/tmp/green_smoke.log`）。
3. **既有断言调整说明**：仅调整 `tests/test_mgr.py::test_sources_view_reads_the_same_delays_as_the_nodes_page` 中「ttl 内缓存是整批」的旧夹具假设：`last_delays={"hk-01":120,"hk-02":300}` + `cache.put("hk-01",120)` 从期望 `{"hk-01"}` 改为期望 `{"hk-01","hk-02"}`（measured_count 1→2），保留并强化「来源页与节点页同源」断言；未删弱任何断言。
4. **四类边界回归守卫**（修复前后均绿，非新增红绿）：
   - 命令见 `runs/7597-1/tmp/boundary_guards.log`：`.venv/bin/python -m unittest -v` 逐条跑历史恢复缺失/成功同步/无效与 reload 回滚、`sources_refresh_route_and_view_keep_per_source_diff_analysis`、`cron_route_impossible_expressions_400_and_no_mutation`、`import_url_impossible_cron_400_without_fetch`、`test_geo_refresh_keeps_old_purity_freshness`、`test_analyze_delays_scope_keeps_purity_ledger_and_old_info_ts_when_off`、`test_geo_refresh_does_not_touch_purity_health_ledger`、`test_multi_source_refresh_analysis_is_per_source_and_top_is_aggregate`、`test_source_refresh_auto_analysis_keeps_purity_ledger_when_ipq_disabled`、`test_set_source_cron_rejects_never_matching_without_disk_change`、`test_add_source_rejects_unschedulable_cron_without_side_effect` 及 `TestProdPostcheck` 四类边界正反例（history/cron/per-source diff/ipq ledger）。
   - 输出：`Ran 19 tests in 2.678s` / `OK`。

## 验证结果（实现后回填）

- 三条门禁（仓库根 `pipeline.conf` 的 `gate` 原命令，现跑）：
  - `.venv/bin/python tests/run_all.py` → `Ran 986 tests in 85.777s` / `OK` / `mihomo-pool tests: 986/986 passed`（15 模块，0 skip；基线 979 + 新增 7）。
  - `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域` / `ui-audit: OK`。
  - `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。
  - 组合退出码 `GATE_RC=0`（日志 `runs/7597-1/tmp/gate_run_all.log`、`gate_ui.log`、`gate_contrast.log`）。
- 面板节点页 smoke 连跑 3 次全绿：`node tools/panel-nodes-smoke.mjs` ×3 退出码均为 0（日志 `runs/7597-1/tmp/smoke_1.log`..`smoke_3.log`；含 item 221 并行/加载态/重排/动画/序号/滚动跟随既有场景）。
- 相关回归：`.venv/bin/python -m unittest tests.test_mgr` → `Ran 499 tests in 16.298s` / `OK`；`tests.test_api tests.test_panel_js tests.test_prod_postcheck` → `Ran 254 tests in 31.844s` / `OK`。
- `python3 tools/baseline_stats.py` → `test_mgr.py: 499`、`test_panel_js.py: 118`、`total def test_: 986`、`modules: 15`。
- 范围检查：改动仅 `mihomo_mgr.py`、`index.html`、`tests/test_mgr.py`、`tests/test_panel_js.py`、`tools/panel-nodes-smoke.mjs`、`docs/TEST_PLAN.md`、`docs/API_CONTRACT.md`、`docs/PR_PLAN.md`、`README.md`、`docs/plan/item228-delay-visibility-after-scoped-test.md`；无 `runtime/`、`configs/`、`bin/`、`.env`、部署/生产/危险区改动；不 tag、不发布。
- 文档/契约守卫随门禁通过（`tests/test_docs.py`、`tests/test_skill_contract.py`、`tests/test_architecture.py` 均在 986 条内）。
