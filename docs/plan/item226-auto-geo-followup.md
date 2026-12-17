# item 226：后台自动测速单轮 geo 预算截断导致 `geo.last_status=partial` 持续

> 基线：`origin/master` `485ca5b0214a1987783bb406ede78550ae6c4b62`（含 item 225 已合并）；分支 `fix/item-226-auto-geo-followup`（只推 `origin`，不推 `master` / 不碰 `upstream`）。
> 任务书：`/home/xirizhi/.orca/bots/mihomo-pool/scratch/item226-auto-geo-followup-spec.md`。
> 范围：只改仓库内可逆代码/测试/文档；不碰 `server.py` / `index.html` / `static/` / `tools/prod_postcheck*` / `deploy/` / 生产 / 危险区；不改 `runtime/`、`configs/`、`bin/`、`.env`；不打 tag、不发布。

## 加载记录

已加载：mihomopool-dev → pipeline-dev → leader → neat-freak

（按实际 `skill` 工具加载顺序；交棒前与回执「已加载」逐项一致。）

## 根因 / 调用链

- 生产 `3124f46`：`_auto_loop` 全量 `refresh_delays()` → 内部仅调用一次 `check_ip_quality()`，共享全局 `IPQ_BUDGET_S=45s`；生产两轮自动测速各 `skipped_budget=9`、`geo.last_status=partial`、`failures=3`，`US-San Jose-82214-bupb`（delay 998ms）缺实测 IP/geo，item 217 只读 postcheck 的 `geo_delayed` + `geo_health` 真实 FAIL。
- 前端 item 221 在「测速全部」后已有第二遍：`POST /api/v1/nodes/test {nodes: measured_names, analyze_only:true}` → `analyze_delays(scope)` → `check_ip_quality(scope=nodes)`，只分析刚测出的节点、不重测延迟；后台 `_auto_loop` 没有这遍补齐。
- 调用链：`_auto_loop`（`mihomo_mgr.py:9125`）→ `refresh_delays()`（全量，内部 `_refresh_delays_impl` 末尾 `check_ip_quality()` 一次）→ 返回 `DelayRefresh` 本体 `{node: delay}` + `.ipq` 回执 → 自动测速计数/日志 → 国家分区。修复只接在 `_auto_loop` 全量测速之后，`refresh_delays()` 本身不改。

## 方案

新增 `Pool._auto_geo_missing_nodes()` 与 `Pool._auto_geo_followup(res)`，由 `_auto_loop` 在全量 `refresh_delays()` 之后调用：

- 触发：`runtime_ok` 为真、首轮 `res.ipq` 是回执 dict、且首轮 geo 非 `ok` 或有 `skipped_budget` / `skipped_cap` / 有延迟节点缺实测 IP/geo（`ip` 非合法 IP、缺 `country`/`city`/`lat`/`lon`）；首轮全绿（`status=ok` 且无缺节点、无截断）不触发。
- 补齐：按 item 221 同一语义调用 `check_ip_quality(scope=刚测出的有延迟节点)`，不重测延迟、不触碰 `refresh_delays` 的返回值形状；`ipq_enabled=0` 时由 `check_ip_quality` 既有语义只更新 geo/ip、不动旧 `node_quality[*].info_ts` 与顶层纯度 health 账本。
- 有界：最多 `AUTO_GEO_FOLLOWUP_MAX=2` 次（总 3 遍）；每遍后重算缺 IP/geo 节点与 `status/skipped_budget/skipped_cap`，达到 `status=ok` 且无缺节点/无截断即停，或本轮各项均无进展即停，禁止无限循环。
- 如实：真实探测失败（`node_failures`）/仍被预算/上限截断时保留 `partial`/`fail` 与原因，不伪造 IP/坐标/`ok`；`runtime_ok=False`（含测速后变为 false）不触发。
- 日志：每次 follow-up 记一行 `auto-geo follow-up i/2: status=... skipped_budget=... skipped_cap=... missing=... -> status=... skipped_budget=... skipped_cap=... missing=...`；不把 traceback 折进日志行。
- 调用方/消费者：自动线程 `_auto_loop` 串行（不新增线程）；`check_ip_quality` 既有 `_ipq_run_lock` 单飞保护与手动测速/`analyze_only` 共用，不并发双跑；`last_auto_test` 计数、`auto_test_s` 间隔、`_supervise`、失败退避均不变；状态视图 `status.ipq_health.geo` 由 `check_ip_quality` 的 `_ipq_note_run` 自然更新到最后一轮结果。
- 不选做法：不在 `refresh_delays()` 内直接循环（会改变手动全量路径的耗时/回执形状/锁内行为，并影响既有测试）；不新开线程或定时器（会引入并发双跑）；不改 `IPQ_BUDGET_S` / 探测端点 / 纯度口径 / 协议字段。

## 影响面清单 + 负例测试（先红后绿）

| # | 影响面 | 受影响的接口/字段/聚合数/文案与刷新路径 | 状态文件与落盘/迁移 | 计数/不变量 | 调用方/消费者 | 失败/空/缺字段/未知/恢复路径 | 负例测试（修复前红 → 修复后绿） |
|---|---|---|---|---|---|---|---|
| 1 | 后台自动测速 geo 跟随补齐 | `Pool._auto_loop` 在 `refresh_delays()` 后调用 `_auto_geo_followup(res)`；`status.ipq_health.geo` 的 `last_status/last_run_ts/last_ok_ts/failures/last_fail/last_run/skipped_budget/skipped_cap/node_failures` 随末遍 `check_ip_quality(scope=有延迟节点)` 更新；`/api/v1/nodes` 行 `ip/country/city/lat/lon/ip_ts/info_ts/geo_source` 补齐；日志新增 `auto-geo follow-up i/2: ...`；不改任何路由/字段名/返回形状 | 仍只由 `_check_ip_quality_impl` 在 `runtime/ipq.json` 三键 `nodes/ips/node_ip` 落盘（失败/截断不写假缓存）；不新增状态文件/字段，旧 `ipq.json` 格式兼容 | 补齐后 `geo.last_status=ok`、`geo.failures=0`、`geo.last_ok_ts` 更新、`geo.node_failures={}`、`last_run.skipped_budget=0`、`last_run.skipped_cap=0`，且所有整数延迟节点 `ip` 合法、`country/city/lat/lon` 齐全、`geo_source=measured`；总遍数 ≤3（follow-up ≤2）；`last_auto_test` 的 `total/measured/usable/ok/ts` 与 `auto_test_s` 间隔不变；不重测延迟（`refresh_delays` 只调一次） | `_auto_loop`（自动线程）；`status.ipq_health_view()`、`/api/v1/nodes`、面板地理/未定位展示、`tools/prod_postcheck.py` 的 `geo_delayed`/`geo_health` 只读消费者；手动 `refresh_delays()` 与前端 `analyze_only` 保持原样 | 首轮已 `ok` 且全覆盖/无截断不触发；`runtime_ok=False`（含首轮测速后变 false）不触发；真实探测失败（探不到出口 IP）保留 `partial/fail`、原因与 `node_failures`，不伪造 `ok`、不无限循环；`skipped_budget=0` 但真实失败也受有界+无进展停止；空延迟节点列表不触发不抛错；`ipq` 缺失/非 dict 时不触发 | `TestAutoGeoFollowup.test_auto_loop_budget_truncated_first_round_follows_up_to_ok`、`test_auto_loop_follows_up_only_when_first_geo_not_ok`、`test_auto_loop_real_probe_failure_stays_partial_and_does_not_loop`、`test_auto_loop_follows_up_only_when_runtime_ready`、`test_auto_loop_followup_is_bounded_and_stops_after_progress_or_no_progress` |
| 2 | `ipq_enabled=0` 纯度账本（四类边界 2） | 跟随补齐在纯度关闭时只更新 geo/ip 字段；不写纯度分（`score/score_parts/sources` 保持旧值）、不推进顶层 `ipq_health` 的 `last_run_ts/last_ok_ts/failures/last_fail/last_status/last_run/last_skip/skipped_budget/skipped_cap/sources`；只写 `ipq_health.geo` | `ipq.json` 地理查询记 `ips[ip].geo_ts`、不刷新旧纯度情报 `ts`；节点→IP 6h / IP 情报 48h 缓存与旧记录兼容 | 旧 `node_quality[*].info_ts` 不被改成 `now`；旧记录缺 `info_ts` 按 `ts` 语义保留（`_qscore` 过期判据不变）；顶层纯度账本逐字段不变；地理最终 `ok`/缺节点 0 | 纯度视图、`_qscore`/`_eff_score`/自动取路/节点页纯度列 | 旧记录缺 `info_ts`、旧 `ipq.json` 缺 `geo_ts`、地理失败/skip 时仍只进 `geo` 账本，不动顶层 | `TestAutoGeoFollowup.test_auto_loop_followup_keeps_purity_ledger_when_ipq_disabled`（真实 `check_ip_quality(scope=...)`，先红后绿） |
| 3 | 历史恢复同步（四类边界 1） | 不改 `/api/v1/history/restore`、来源列表/`configs/source.yaml`/运行时节点数/`sources` 视图/ reload 路径 | 不改 `configs/history`、`configs/sources*`、`runtime/` 恢复/回滚逻辑 | 恢复后 sources 文件/`source.yaml`/运行时节点数/sources 视图一致且 reload 成功；失败回滚与缺失/无效文件负例保持 | `server.py` history 路由、面板恢复流程 | 失败回滚旧配置、无效/缺失 history 文件明确报错不残留 | 存量守卫现跑（不触碰本路径）：`test_api.TestApi.test_history_restore_*`（3 条）与 `test_mgr` 恢复用例 |
| 4 | 按来源 `diff.analysis`（四类边界 3） | 不改来源刷新/`diff.analysis` 聚合；本批改动只在自动测速 geo 跟随路径 | 不改 `sources.json`/来源单文件/`source_meta`/缓存清理 | 多来源同批刷新每来源 `last_diff.analysis` 只统计自身新增、顶层为各来源之和、部分失败按来源归属；视图/API 一致 | 来源页、`sources_view`、`/api/v1/sources` | 部分失败不掩盖、不误归属；旧来源文件缺字段不编造 | 存量守卫现跑：`test_api.TestApi.test_sources_refresh_route_and_view_keep_per_source_diff_analysis`、`test_mgr.TestSourceScheduleAndScheduler.test_multi_source_refresh_analysis_is_per_source_and_top_is_aggregate`、`test_new_node_analysis_failure_is_visible_not_fabricated` |
| 5 | cron 可调度性（四类边界 4） | 不改 `normalize_cron`/`parse_cron`/`import_url`/`sources/cron`/`set_source_cron` | 永不匹配表达式（如 `0 0 31 2 *`）不落盘、不改原 cron | `normalize_cron`/`parse_cron` 拒绝；接口 400 且不拉取不改原状态 | 来源调度器、导入/保存接口 | 语法合法但永不匹配也拒绝；非法/空值可读报错 | 存量守卫现跑：`test_mgr.TestCronExpression`、`TestSourceScheduleAndScheduler.test_set_source_cron_rejects_never_matching_without_disk_change`、`test_api.TestApi.test_cron_route_impossible_expressions_400_and_no_mutation`、`test_import_url_impossible_cron_400_without_fetch`、`test_import_url_impossible_cron_keeps_existing_sources` |
| 6 | 文案 / 文档 / 计数 | `README.md` 后台自动测速/地理触发说明补一句跟随补齐；`docs/API_CONTRACT.md` 刷新路径口径；`docs/TEST_PLAN.md` 用例计数；`docs/PR_PLAN.md` 相关说明；本 plan | 无 | `run_all` 用例计数与本表一致、以当轮输出为准；文档守卫（路由/相对链接）通过 | 面板/README/契约消费者、检查轮 | 不写死未实测数字；不删不弱化既有断言 | 门禁现跑（`test_docs.py` + 全量） |

### todo

- [x] 0. 写 plan + 列影响面清单/负例清单（本文件）；基线门禁与计数实测。
- [x] 1. 先写 `TestAutoGeoFollowup` 负例并确认修复前红（贴命令与失败输出）。
- [x] 2. 实现 `_auto_geo_missing_nodes` / `_auto_geo_followup` 并在 `_auto_loop` 接入；修复后转绿。
- [x] 3. 验证四类边界存量守卫 + 本批 `ipq_enabled=0` 纯度账本负例（红→绿）。
- [x] 4. 文档同步：README / API_CONTRACT / TEST_PLAN / PR_PLAN / 本 plan（完成记录与红绿证据）。
- [x] 5. 门禁三条 + panel smoke 现跑全绿；neat-freak 收尾；提交并推 `origin`；开 PR 到 ready to merge。

## 验证记录

### 基线（2026-12-17，动手前，`master` `485ca5b` 分支起点）

- `.venv/bin/python tests/run_all.py && node tools/ui-audit.mjs && node tools/contrast-check.mjs`
  → `Ran 979 tests in 86.878s` / `OK` / `mihomo-pool tests: 979/979 passed`；`ui-audit: OK`（`52 pass / 0 warn / 0 fail`）；`42/42 过 4.5:1`（日志：`runs/7596-1/tmp/baseline-gate.out`）。

### 负例红 → 绿证据

1. **新增 6 条 `TestAutoGeoFollowup` 修复前（基线 `485ca5b`）全红**
   - 红：`cd /home/xirizhi/Projects/mihomo-pool && .venv/bin/python -m unittest tests.test_mgr.TestAutoGeoFollowup -v`
     → `Ran 6 tests in 0.004s` / `FAILED (failures=6)`；6 条都因 `_auto_loop` 没有 scoped follow-up，`scopes == []`
     （例如 `AssertionError: Lists differ: [['n1', ..., 'n10']] != []`、`[['a','b']] != []`、`[['a','b','c'], ['a','b','c']] != []`；日志：`runs/7596-1/tmp/red.txt`）。
   - 绿（实现后）：`.venv/bin/python -m unittest tests.test_mgr.TestAutoGeoFollowup -v`
     → `Ran 6 tests in 0.103s` / `OK`（日志：`runs/7596-1/tmp/green.txt`）。
     - 覆盖：首轮 `partial+skipped_budget=9+缺 1 个延迟节点` 触发一次 `check_ip_quality(scope=刚测出延迟节点)` 补齐到 `geo.last_status=ok/failures=0/skipped_budget=0/skipped_cap=0/node_failures={}` 且全部延迟节点实测 IP/geo，`refresh_delays()` 只调 1 次、日志 `auto-geo follow-up 1/2: ...`；首轮已 ok+全覆盖不触发；`runtime_ok=False`（含测速后变 false）不触发而 `runtime_ok=True` 同状态触发；真实探测失败保留 `partial/fail`、`failures` 如实累计（≥2）、`node_failures`/原因可见、不编造节点记录、无进展即停只剩 1 遍日志；有进展继续、最多 2 次 follow-up（总 3 遍）且第 2 次无进展即停；`ipq_enabled=0` 真实 `check_ip_quality(scope=...)` 补齐不改旧 `node_quality[*].info_ts`/`score` 与顶层纯度 health 账本（只写 `geo` 子视图）。
2. **相关既有回归（修复后）**：`.venv/bin/python -m unittest tests.test_mgr.TestAutoTestMetric tests.test_mgr.TestNodeGeoDecoupled tests.test_mgr.TestSlowExitIpFallback tests.test_mgr.TestNodeTestConcurrency tests.test_api.TestNodeTestParallelApi -q` → `Ran 40 tests in 1.578s` / `OK`（item 206/221 既有测试不删不弱化；日志 `runs/7596-1/tmp/related.txt`）。

### 四类边界（存量守卫 + 本批不变量回归，现跑）

- **历史恢复**（3 条）：`tests.test_api.TestApi.test_history_restore_success_keeps_sources_files_runtime_and_view_in_sync`、`test_history_restore_invalid_and_reload_failure_roll_back`、`test_history_restore_missing` → `OK`（本批不改恢复路径）。
- **`ipq_enabled=0` 纯度账本**（本批新增 1 条 + 存量 3 条）：新增 `TestAutoGeoFollowup.test_auto_loop_followup_keeps_purity_ledger_when_ipq_disabled`（修复前红→修复后绿，真实 `check_ip_quality(scope=...)` 补齐后顶层纯度 `last_run_ts/last_ok_ts/failures/last_fail/last_status/last_run/last_skip/skipped_budget/skipped_cap/sources` 逐字段不变、旧 `info_ts`/`score` 不变、只写 `geo` 子视图）；存量 `TestNodeGeoDecoupled.test_geo_refresh_keeps_old_purity_freshness`、`test_geo_refresh_does_not_touch_purity_health_ledger`、`test_refresh_delays_runs_geo_even_when_purity_off` → `OK`。
- **按来源 `diff.analysis`**（3 条）：`tests.test_api.TestApi.test_sources_refresh_route_and_view_keep_per_source_diff_analysis`、`tests.test_mgr.TestSourceScheduleAndScheduler.test_multi_source_refresh_analysis_is_per_source_and_top_is_aggregate`、`test_new_node_analysis_failure_is_visible_not_fabricated` → `OK`（不触碰来源刷新路径）。
- **cron 可调度性**（9 条）：`tests.test_mgr.TestCronExpression`、`TestSourceScheduleAndScheduler.test_set_source_cron_rejects_never_matching_without_disk_change`、`tests.test_api.TestApi.test_cron_route_impossible_expressions_400_and_no_mutation`、`test_import_url_impossible_cron_400_without_fetch`、`test_import_url_impossible_cron_keeps_existing_sources` → `Ran 18 tests in 2.422s` / `OK`（四类边界合跑命令见 `runs/7596-1/tmp/four-boundaries.txt`）。

### 最终门禁（仓库根 `pipeline.conf` 的 `gate`，现跑）

- `.venv/bin/python tests/run_all.py` → `Ran 985 tests in 86.911s` / `OK` / `mihomo-pool tests: 985/985 passed`（0 skip，15 模块；基线 979，新增 6 条）
- `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域` / `ui-audit: OK`
- `node tools/contrast-check.mjs` → `42/42 过 4.5:1`
- `node tools/panel-nodes-smoke.mjs` → `OK`（`testAll`/`runNodeTest`/`conflict` 三段全过）
- 三条 + smoke 一起 `exit=0`（日志：`runs/7596-1/tmp/final-gate.out`）

### 改动清单

- 后端：`mihomo_mgr.py`（`AUTO_GEO_FOLLOWUP_MAX=2`；`Pool._auto_geo_missing_nodes()`、`Pool._auto_geo_followup(res)`；`_auto_loop` 在 `auto-test:` 日志后调用 `_auto_geo_followup(res)`；不改 `refresh_delays` 返回形状/路由/字段/状态文件）。
- 测试：`tests/test_mgr.py`（新增 `TestAutoGeoFollowup` 6 条，全部进 `run_all.py`；不删不改既有断言）。
- 文档：`docs/plan/item226-auto-geo-followup.md`（本文件）、`README.md`（自动测速 + 地理触发说明各补一句）、`docs/API_CONTRACT.md`（item 226 刷新路径说明）、`docs/TEST_PLAN.md`（`test_mgr` 493→499、合计 979→985 与覆盖项）、`docs/PR_PLAN.md`（postcheck 段补 item 226 指路）。
- 范围/回滚：只改仓库内可逆代码/测试/文档；不碰 `server.py` / `index.html` / `static/` / `tools/prod_postcheck*` / `deploy/` / 生产 / 危险区 / `runtime/` / `configs/` / `bin/` / `.env`；不 tag、不发布。回滚 = revert 本分支提交（无状态文件迁移，`runtime/ipq.json` 三键结构不变）。

### 生产复验说明（后续发布轮执行，不在开发轮动生产）

- 合并后由发布轮打 `v*` tag 上线，Home 用 master 版本只读 `tools/prod_postcheck.py` 复跑生产：预期自动测速后 `geo_delayed`（全部整数延迟节点实测 IP/geo）与 `geo_health`（`geo.last_status=ok`、`failures=0`、`node_failures={}`、`skipped_budget=0`、`last_run.reason=""`）随自动测速的 follow-up 转 PASS，不再依赖人工点「测速全部」；若真实探测失败/仍截断，postcheck 仍如实报 FAIL（不掩盖）。开发轮不触发生产刷新、不改 `runtime/`/`configs/`。

### 事实面核对（neat-freak）

- 代码：`verified-current`（实现 + 6 条新负例 + 相关既有回归 + 全量门禁现跑）。
- 运行态：`not-applicable`（开发轮不部署/不碰生产；生产复验属合并后发布轮）。
- 文档：`changed-and-verified`（README / API_CONTRACT / TEST_PLAN / PR_PLAN / 本 plan 与代码一致；文档守卫随门禁通过）。
- 规则：`verified-current`（`.dsh/skills/mihomopool-dev/SKILL.md` 必填项齐；未改共享规则/母本/skill）。
- 记忆：`not-applicable`（`pipeline.conf` 无 `memory` 项，本轮未接 Horon）。
- 工作区：`changed-and-verified`（只保留本事项修改；无临时 worktree/脚本/生成物进入提交；提交前复查 `git status`）。
