# item 215：项目治理 A/C —— 退回边界落地、四类边界测试/守卫、隔离前置与 worker 重试接管

## 加载记录

- mihomopool-dev → pipeline-dev → leader（分析前）→ neat-freak（交棒前）

## 基线（2026-12-17，基线 `origin/master` `1ddd678`，含 PR #140）

- 单测：`.venv/bin/python tests/run_all.py` → 926/926 passed，OK（0 skip）
- 面板自查：`node tools/ui-audit.mjs` → 52 pass / 0 warn / 0 fail，OK
- 对比度：`node tools/contrast-check.mjs` → 42/42 过 4.5:1

## 范围与约束

- 只改 `.dsh/skills/`、`tests/`、`docs/`；不改生产代码、部署件、危险区，不新增依赖。
- 从 `origin/master` 切分支 `feat/item-215-governance-boundaries`，只推 `origin`，不碰 `upstream`，不推 `master`。
- 不 tag、不发布；走开发 → 检查 → 合并。
- 现有 926 条用例一条不删、不弱化；新增守卫必须能红能绿。

## 影响面清单（开工前，逐项列）

| 影响面 | 涉及接口/字段/路径 | 状态文件与落盘/迁移 | 计数/不变量 | 调用方/消费者 | 失败/空/缺字段/未知/恢复路径 | 对应负例测试（修复前红 → 修复后绿） |
| --- | --- | --- | --- | --- | --- | --- |
| ① 历史恢复成功路径 | `POST /api/v1/history/restore`；回执 `source`/`reload`/`saved`/`write`；随后 `/api/v1/sources` 视图与 `/api/v1/nodes` | 读 `configs/history` 文件；写 `configs/sources/<id>.yaml`、`configs/sources.json`、`configs/source.yaml`、`runtime/source_meta.json`、`runtime/config.yaml`；不迁移旧字段 | 新来源文件节点数 = `sources_view` 的 `node_count`/`loaded_count`/`merged_count`；`runtime_node_count == merged_total == count_diff 0`；`reload.nodes` = 运行时可操作节点数 | 面板历史恢复按钮、自动化、来源页/节点页 | 历史文件缺失（保留现有 400 用例）；非法/损坏历史文件 409 且不落盘；reload 失败整体回滚来源记录、来源文件、sources.json、source.yaml、source_meta、runtime/config.yaml，恢复旧配置仍可用 | 新增 `test_history_restore_success_keeps_sources_files_runtime_and_view_in_sync`（旧实现只导入不事务同步时红）；新增 `test_history_restore_invalid_and_reload_failure_roll_back`（旧实现 reload 失败残留半套状态时红）；保留 `test_history_restore_missing` |
| ② `ipq_enabled=0` 纯度账本 | 地理刷新/自动分析路径：`check_ip_quality`、`refresh_delays`、来源刷新后的 `check_ip_quality(scope=...)`；字段 `node_quality[*].ip/country/city/lat/lon/ts/ip_ts` 与 `info_ts`、`ipq_health.last_ok_ts/failures/last_run/last_skip` 与 `ipq_health.geo` | `runtime/ipq.json` 的 `nodes`/`ips`/`node_ip`；旧记录缺 `info_ts` 按 `ts` 语义保留；不新建纯度分 | 旧纯度分不被地理刷新救活（过期 95 仍按 60）；`info_ts` 不改写成 now；顶层纯度账本不动；只有 `geo` 账本前进；新节点只有 geo/ip、`score=null`/`score_parts=0`/`sources=[]` | 节点页/来源页、自动测速线程、来源刷新增量分析 | 无延迟/已删节点不探测不残留；失败/预算/上限/零结果不编造、保留旧情报与旧 `info_ts`；批量源失败沿用 48h 旧情报 | 已有 `test_geo_refresh_keeps_old_purity_freshness`、`test_geo_refresh_does_not_touch_purity_health_ledger`、`test_geo_runs_with_purity_off_persists_and_serves_nodes` 等覆盖；本轮新增 `test_source_refresh_auto_analysis_keeps_purity_ledger_when_ipq_disabled`（来源刷新自动分析也不动旧 `info_ts`/顶层账本；旧实现会写 `last_ok_ts` 或 `info_ts` 红） |
| ③ 多来源 `diff.analysis` | `refresh_url_sources` 回执 `results[*].diff.analysis` 与顶层 `diff.analysis`；`configs/sources.json` 每来源 `last_diff.analysis`；`GET /api/v1/sources` 的 `sources[*].last_diff`；聚合计数 `added/removed/unchanged` | 每来源 `sources.json` 内 `last_diff` 落盘；顶层聚合不落盘（回执给）；旧记录缺字段归一为 null | 每来源 `analysis.requested` 只数该来源新增且仍在合并池的节点；顶层 `requested/analyzed/failed` = 各来源之和；状态 `none`/`ok`/`partial`/`fail`/`error`；部分失败只归属失败来源，原因串只进失败的来源 | 面板来源页 diff 展示、脚本消费者、调度器回执 | 未变来源 `requested=0,status=none,reason=""`；单来源分析失败不阻塞刷新；重载失败时 `last_diff=null` 且整批 `ok=false` | 已有 `test_multi_source_refresh_analysis_is_per_source_and_top_is_aggregate`、`test_multi_source_partial_analysis_failure_is_attributed_per_source`；本轮为前者补 `sources_view` 断言，并新增 `test_sources_route_exposes_per_source_last_diff_analysis`（旧实现每来源复制整批 analysis 时红） |
| ④ cron 可调度性 | `normalize_cron`/`parse_cron`（语法）/`cron_next_run`（可调度性）；`Pool.add_source`、`Pool.set_source_cron`、`POST /api/v1/config/import_url`、`POST /api/v1/sources/cron` | 非法或永不匹配表达式不写 `configs/sources.json`、不写来源文件、不改原 `cron`/`next_run`；`import_url` 拉取前拒绝 | `0 0 31 2 *` 等语法合法但永不匹配表达式：导入/保存/接口路径明确拒绝；合法 cron 统一规范化并给出未来 `next_run` | 面板来源 cron 输入、导入订阅接口、调度器、脚本消费者 | 空串=清空；非法语法（段数/范围/步长）与永不匹配分别给可读原因；写盘失败回滚内存并带 `saved:false`/`write` | 已有 `test_impossible_date_raises`、`test_import_url_impossible_cron_400_without_fetch`、`test_import_url_impossible_cron_is_400_before_fetch`、`test_add_source_rejects_unschedulable_cron_without_side_effect`；本轮新增 `test_set_source_cron_rejects_never_matching_without_disk_change`、`test_cron_route_impossible_expressions_400_and_no_mutation`、`test_import_url_impossible_cron_keeps_existing_sources`（旧实现 `add_source`/`import_url`/`sources/cron` 会落盘或拉取时红） |
| 项目 skill 契约 | `.dsh/skills/mihomopool-{dev,check,release}/SKILL.md`；dev 影响面清单+负例测试+已加载；check 不变量/反例实验+四类边界+已加载；release 隔离前置+worker 重试/接管+分工排期 | 文档无状态文件 | 每个必填关键词/章节存在；缺失即门禁失败；helper 负例自测能识别缺失 | 后续开发轮/检查轮/发布轮的执行者与检查轮凭据核对 | 文件缺失或关键词缺失 → 测试失败并列出缺项 | 新增 `tests/test_skill_contract.py`：先在旧 skill 上红（缺章节/关键词），补齐 skill 后绿；helper 负例自测见临时文件缺项命中 |

## 四类边界矩阵（触发路径 / 不变量 / 测试位置 / 负例证据）

| 边界 | 触发路径 | 不变量 | 测试位置 |
| --- | --- | --- | --- |
| ① 历史恢复同步 | `POST /api/v1/history/restore` → `_pool_import_and_reload` → `add_source_and_reload` → `rebuild_source` + `reload` | 恢复成功：来源记录/来源文件/source.yaml/运行节点数/sources 视图一致且 reload 成功；失败：整体回滚、无半套状态、旧配置可用 | `tests/test_api.py`（新增 2 条 + 保留 missing） |
| ② 纯度关账本 | `check_ip_quality`（手动/自动/来源刷新 scope）与 `refresh_delays` | `ipq_enabled=0` 只写 geo/ip；旧 `node_quality[*].info_ts` 与顶层 `last_ok_ts`/纯度 health 账本不变 | `tests/test_mgr.py`（已有 3 条 + 新增来源刷新自动分析 1 条） |
| ③ 多来源 diff | `refresh_url_sources` 多 URL 来源同批刷新 → 每来源 `diff.analysis` 与顶层聚合 → `sources.json`/`/api/v1/sources` | 每来源只统计自身新增；顶层=各来源之和；部分失败按来源归属 | `tests/test_mgr.py`（已有 2 条 + 补 view 断言）、`tests/test_api.py`（新增 API 视图 1 条） |
| ④ cron 可调度性 | `add_source` / `set_source_cron` / `import_url` / `sources/cron` | 语法合法但永不匹配表达式拒绝且不落盘、不拉取、不改原 cron；语法非法明确 400 | `tests/test_mgr.py`（已有 + 新增 1 条）、`tests/test_api.py`（新增 2 条）、`tests/test_import_convert.py`（已有） |
| 交棒/已加载 | 三个项目 skill 审查 | 必填章节/关键词齐全；回执与 plan 的「已加载」一致 | `tests/test_skill_contract.py`（新增） |

## 隔离前置与 worker 重试接管排期说明（写入 release skill + 本文档）

- **分工**：最后几个 PR（207/209 等）仍在开发/检查并行线时，发布准备同步推进，不等合并后才开始。
- **隔离前置（不占 8006/生产）**：打 tag 前把隔离 18077 切到候选提交并验收：
  - `git -C <repo> archive <sha> | tar -x -C iso/code`，写 `code/.iso-build-commit=<完整 sha>`，保留 `bin/`/`geo/`/`.env`/`ports.conf`；
  - 跑 `./iso-reset.sh` 要求 `RC=0`；核 `panel_version.commit` 等于候选提交、节点数/延迟/geo、端口条目与 probe 基线；
  - 207/209 夹具用本地确定性代理节点：`iso/fixtures_server.py` 监听 `127.0.0.1:21010–21036`；`sub-29` 保持 29 节点→23 合并/6 重复；`cron-diff` 保持 v1/v2 语义不变；不依赖真实机场上游。
- **排期**：隔离切版/夹具准备与最后 PR 开发并行；合并后发布前只补最终核对；发布轮只做 tag/上线/只读核对，不负责临时改隔离环境；发布后再补做隔离前置视为缺陷。
- **worker 失败重试/接管**：
  - autoloop 遇 `proxy_unavailable` 等自动退避重试，并保留主检出未提交改动；
  - 接管前先查：`rules.mjs runs` + `agent-autoloop why <轮次>` + `git status`/`git branch`，确认原轮状态与保留改动，不重复派工；
  - 接管须核实原会话已终止、无在途任务；按 `item-owner.py release/reclaim` 记录接管证据（原 RUN、终态、分支、保留提交/改动、新 RUN），确认后再继续；未确认不得抢占。

## todo

- [x] 先写 `tests/test_skill_contract.py` 并对旧 skill 跑出红，补齐三个项目 skill 后转绿
- [x] 补 ① 历史恢复成功路径 + 非法/重载失败回滚用例（test_api）
- [x] 补 ② 来源刷新自动分析在 ipq_enabled=0 下不动旧 info_ts/顶层账本用例（test_mgr）
- [x] 补 ③ 多来源 diff.analysis 的 sources_view/API 视图断言
- [x] 补 ④ 永不匹配 cron 在 set_source_cron/import_url/sources/cron 的拒绝+不落盘/不拉取/不改原 cron 断言
- [x] 每条新增/补强守卫做一次旧实现/缺失项必红、恢复后绿，记录命令与证据
- [x] 更新 `docs/TEST_PLAN.md` 计数与测试说明；新增本 `docs/plan/governance-boundaries.md`
- [x] 三条门禁现跑全绿 0 skip（用例数以当轮输出为准）
- [x] 加载 neat-freak：文档与代码对齐、清理工作区残留
- [ ] 提交、推 `origin` 工作分支（不推 master/upstream），发检查事件

## 改动清单（实现完成后回填）

- `.dsh/skills/mihomopool-dev/SKILL.md`：新增「开工前：影响面清单 + 负例测试（必须）」（含四类边界）与交棒「已加载：…」/负例红绿证据必填要求。
- `.dsh/skills/mihomopool-check/SKILL.md`：新增「针对本次变更的不变量/反例实验（必须）」、四类边界必查项、plan/回执凭据核对与退回条件。
- `.dsh/skills/mihomopool-release/SKILL.md`：新增「发布前隔离前置（与最后几个 PR 开发并行）」「worker 失败重试/接管」「分工/排期」。
- `tests/test_skill_contract.py`（新增）与 `tests/run_all.py`：三个项目 skill 必填章节/关键词契约守卫（5 条）+ helper 负例自测，纳入门禁模块列表（14 个模块）。
- `tests/test_api.py`（+5 条）：历史恢复成功同步/非法与 reload 失败回滚；多来源刷新 API/视图按来源归属；`sources/cron` 与 `import_url` 永不匹配 cron 拒绝且不改原状态。
- `tests/test_mgr.py`（+2 条，补强 2 处断言）：`set_source_cron` 永不匹配不落盘；纯度关闭来源刷新自动分析不动旧 `info_ts`/顶层账本；多来源刷新 `sources_view` 断言；`cron_next_run` 对更多永不匹配表达式的断言。
- `docs/TEST_PLAN.md`、`docs/ARCHITECTURE.md`：同步测试总数（938）、14 模块与 item 215 守卫说明。
- `docs/plan/governance-boundaries.md`（新增）：影响面矩阵、四类边界矩阵、隔离前置与 worker 重试接管排期、改动清单与验证证据。

## 负例红 → 绿证据（命令与结果）

> 旧实现/缺失项均在临时树验证，不改动生产代码；当前分支实现下同一条用例全部转绿。

1. **skill 契约守卫**（`tests/test_skill_contract.py`）
   - 红：补 skill 前 `.venv/bin/python -m unittest tests.test_skill_contract -v` → 3 failures（dev/check/release 必填关键词缺失），日志 `runs/7517-3/tmp/skill_contract_red.log`。
   - 绿：补齐三个 skill 后同命令 → `Ran 5 tests ... OK`（含 helper 负例自测），日志 `skill_contract_green.log`。
2. **① 历史恢复同步/回滚**（`test_api.TestApi.test_history_restore_success_keeps_sources_files_runtime_and_view_in_sync` / `..._invalid_and_reload_failure_roll_back`）
   - 红：在修复前提交 `d8b73d6` 临时树（只复制本轮测试）运行两条 → 1 error（旧 `sources_view` 无 `runtime_node_count`）+ 1 failure（reload 失败后来源记录/文件残留，快照不一致），日志 `red_restore_d8b73d6.log`。
   - 绿：当前分支（`1ddd678` + 本轮）两条 → `Ran 2 tests ... OK`。
3. **② `ipq_enabled=0` 纯度账本**（`test_source_refresh_auto_analysis_keeps_purity_ledger_when_ipq_disabled` 及既有两条 geo 账本用例）
   - 红：在 `1ddd678` 临时树反向应用 `021b71c` 的地理/账本修复后运行三条 → 3 failures（旧实现改写顶层 `last_run_ts`、把过期 95 分刷新成 95、`info_ts` 被改写成 now），日志 `red_geo_oldimpl.log`。
   - 绿：当前分支三条 → OK。
4. **③ 多来源 `diff.analysis`**（`test_mgr...test_multi_source_refresh_analysis_is_per_source_and_top_is_aggregate`、`test_api...test_sources_refresh_route_and_view_keep_per_source_diff_analysis`）
   - 红：在修复前提交 `a0c8ee2` 临时树运行两条 → 2 failures（`1 != 2`：旧实现把整批聚合复制到每个来源，来源视图/回执 requested 都变成 2），日志 `red_d3d4_a0c8ee2.log`、`red_diff_api_a0c8ee2.log`。
   - 绿：当前分支两条 → OK。
5. **④ cron 可调度性**（`test_set_source_cron_rejects_never_matching_without_disk_change`、`test_cron_route_impossible_expressions_400_and_no_mutation`、`test_import_url_impossible_cron_keeps_existing_sources`；既有 `test_add_source_rejects_unschedulable_cron_without_side_effect`）
   - 红：`a0c8ee2` 临时树（修复前）`import_url` 永不匹配 cron 拉了网络（`[] != [call(...)]`），`add_source` 不拒绝（`ValueError not raised`）；再构造缺失 `cron_next_run` 校验的临时实现运行 `set_source_cron`/`sources/cron` 两条 → 6 failures（返回 200 并把 `0 0 31 2 *` 落盘成 `cron`、`next_run=null`），日志 `red_d3d4_a0c8ee2.log`、`red_cron_missing_guard.log`。
   - 绿：当前分支全部 → OK。

## 验证结果（2026-12-17，分支 `feat/item-215-governance-boundaries`，基线 `1ddd678`）

- 单测：`.venv/bin/python tests/run_all.py` → `Ran 938 tests ... OK` / `mihomo-pool tests: 938/938 passed`，0 skip（基线 926，新增 12 条）
- 面板自查：`node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail`，`ui-audit: OK`
- 对比度：`node tools/contrast-check.mjs` → `42/42 过 4.5:1`
- 面板节点页 smoke：`node tools/panel-nodes-smoke.mjs` → `panel-nodes-smoke: OK · 节点 / 延迟 / 出口 IP / 地理位置 / 状态`，`共 2 行 · 3 个节点`（本轮不改面板代码，仅做回归确认）
- 生产代码/部署件/危险区：未改（`git diff --stat origin/master...HEAD` 仅 `.dsh/skills/`、`tests/`、`docs/`）
- 未验项：无（本轮不涉及真实出口连通性/登录浏览器/内核升级/上线；上线属于发布轮，不 tag）
