# item 217：上线后生产只读 postcheck 不变量（M1-1 前小 PR）

## 加载记录

- mihomopool-dev → pipeline-dev → leader（分析前）→ neat-freak（交棒前）

> 回执「已加载：…」与本行逐项一致。

## 基线（2026-12-17，基线 `origin/master` `ac2d507`）

- 分支：`feat/item-217-postcheck`（从 `ac2d507` 切出，只推 `origin`，不推 `master`/`upstream`）。
- 单测：`.venv/bin/python tests/run_all.py` → `Ran 938 tests in 71.961s` / `938/938 passed`，OK（0 skip，14 模块）。
- 面板自查：`node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`，OK。
- 对比度：`node tools/contrast-check.mjs` → `42/42 过 4.5:1`。
- 生产只读采样（2026-12-17）：`http://192.168.1.4:8006`，`panel_version={source:"image",commit:"c0e31da43f03",dirty:false}`，`runtime_ok=true/core_alive=true/state_errors=[]`，`node_count=298`、`/nodes?dedupe=0` 返回 298 行，`sources` 2 条（`clash` node 283/loaded 275/merged 275，`clash-577ed6` node 29/loaded 23/merged 23；顶层 `runtime_node_count=298/merged_total=298/count_diff=0`）。后台测速/地理持续运行，14:44 采样为 79 个整数延迟节点 / `geo.records=164=quality_records`，15:0x 复跑 postcheck 时已推进为 87 个整数延迟节点 / `records=178=quality_records`（两次都有实测 `ip/country/city/lat/lon/geo_source=measured/ip_ts/info_ts`）；`ipq_enabled=0`、`ipq_health.enabled=false`、`geo_enabled=true`、`geo.last_status="ok"`、`geo.last_run.quality_updated=false`，3 个 listener/端口条目（22001 random3、22002 sticky、22003 specify，members 各 3；`alive` 随测速时点从 3 变 2，属于动态值，默认基线只钉端口/名称/模式/成员数/listener/probe 状态，不钉 alive）。采样仅 GET，未写生产；输出不打印 token/订阅 URL。
- 本批只新增零依赖只读脚本 + 测试/文档/skill；**不改 `server.py` / `mihomo_mgr.py` / `static` 行为**，不改共享流水线/规则母本，不 tag、不发布、不碰 NAS/生产/危险区。

## 用户目标与方案

目标是给上线后、交接产品体验前的只读核对一把 fail-closed 的尺子：`tools/prod_postcheck.py` 一次拉取 `/health`、`/api/v1/status`、`/api/v1/sources`、`/api/v1/nodes?dedupe=0`、`/api/v1/listeners`、`/api/v1/portentries`，逐项输出 `PASS/FAIL <id> <证据摘要>`，汇总 `N passed, M failed`；任何不一致 exit 非 0（运行失败 1、参数/配置错误 2），不自动修复、绝不写生产。发布轮（`mihomopool-release`）上线后调用它并把完整脱敏输出存发布回执/item；参数化 profile 便于后续跨项目推广。

## 影响面清单（开工前，逐项列）

| # | 影响面 | 接口/字段/聚合数/文案/刷新路径 | 状态文件与落盘/迁移 | 计数/不变量 | 调用方/消费者 | 失败/空/缺字段/未知/恢复路径 | 对应负例测试（修复前红 → 修复后绿） |
| --- | --- | --- | --- | --- | --- | --- | --- |
| ① | 调用方与发布步骤 | 新增 CLI `tools/prod_postcheck.py`；发布轮上线后核对步骤改为调用它；不改任何 HTTP 路由/响应/面板文案 | 不读不写 `runtime/`、`configs/`、`.env`；只读环境变量里的 base URL/token | 脚本退出码 0=全过、1=检查失败、2=参数/配置错误；输出必须含逐项 `PASS/FAIL` 与 `N passed, M failed` | 发布轮 `mihomopool-release`、负责人上线后核对、产品体验前自检、未来 CI/gate | 缺参数/未知 profile 字段 → 2；连不上/超时/非 200/坏 JSON → FAIL（1）；任何失败不自动修复 | `test_positive_fixture_passes_and_read_only`、`test_health_failures`、`test_profile_and_field_map_override` |
| ② | 输入/配置与脱敏 | `--base-url`/`MPOOL_BASE_URL`、`--token-env`（默认 `MPOOL_TOKEN`，只从 env 读）、`--expect-commit`/`MPOOL_EXPECT_COMMIT`（12/40 位规则）、`--expect-tag`、`--tag-commit-map`、`--baseline`、`--timeout`、`--profile-json`/`--field-map` | profile/baseline 只读本地 JSON；token 不落盘；拒绝 URL 内 token/userinfo | 任何 secret 不出现在 stdout/stderr/异常；token 不被写入请求 URL/日志 | 发布轮、脚本调用者 | token 缺失 → 请求 401 走 FAIL；URL 带 token → 配置错误 2；未知 profile/baseline 字段 → 配置错误 2；异常统一捕获并脱敏，不吐 traceback | `test_token_not_in_output_or_error`、`test_baseline_missing_invalid_unknown_fields`、`test_profile_and_field_map_override` |
| ③ | 接口/字段映射（默认 profile，实测字段） | `/health`: `ok/runtime_ok/nodes`；`/api/v1/status` 包一层 `{ok,status}`：`status.runtime_ok,core_alive,state_errors,node_count,port_entries,port_range,settings.ipq_enabled,panel_version{source,commit,dirty},ipq_health{enabled,geo_enabled,quality_records,geo{last_status,last_run{status,reason,quality_updated},records,failures,node_failures,last_fail}}`；`/api/v1/sources`: 顶层 `runtime_node_count/merged_total/count_diff`、每行 `id/enabled/file_state/file_error/nodes/loaded_count/merged_count/cron/next_run/last_status/last_diff`；`/api/v1/nodes?dedupe=0`: `node_count/nodes[]` 行 `name,delay_ms,availability,ip,country,city,lat,lon,geo,geo_source,ip_ts,info_ts,quality`；`/api/v1/listeners`: `core_up,listener_ok,listener_unknown,problems,unchecked,skipped,count,listeners[{port,state,note}],range`；`/api/v1/portentries`: `range,entries[{port,name,mode,enabled,members,alive,listener_ok,listener_state,probe{ok}}]` | 无 | 字段路径全部走 profile 映射，缺失/未知值 fail-closed 不猜（如 sources `loaded_count` 映射为逻辑 `loaded`） | 发布轮、未来跨项目 profile | 缺接口/缺字段/未知枚举（如 source `last_status` 不在 never/ok/failed、listener `state` 不在 ok/foreign/none/unknown）→ FAIL；空列表/空对象 → FAIL | `test_health_failures`、`test_version_panel_*`、`test_status_runtime_failures`、`test_listeners_portentries_baseline_*` |
| ④ | 计数/不变量（298-vs-23 类） | `/health.nodes`、`status.node_count`、`/nodes?dedupe=0` 行数/`node_count`、`sources.runtime_node_count`、`sources.merged_total`、`sources.count_diff`、每行 `nodes/loaded_count/merged_count` | 无 | `health.nodes == status.node_count == len(nodes) == nodes.node_count == sources.runtime_node_count`；`sum(enabled.merged_count) == merged_total == runtime_node_count`；`count_diff == runtime_node_count - merged_total == 0`；每行 `0 < loaded_count <= node_count` 且 `0 <= merged_count <= loaded_count`；`sum(node_count) >= sum(merged_count)`；`status.port_entries == 启用条目数` | 面板总数/来源页/节点页、上线后核对 | sources 有加载 0/缺计数/缺 `count_diff`/`count_diff != 0`/`merged` 与运行时不一致 → FAIL；即使 `node_count=23` 也不放行 | `test_298_vs_23_count_mismatch_fails`、`test_nodes_counts_and_source_integrity_fail_closed` |
| ⑤ | 有延迟节点出口 IP/地理/经纬度（206 类） | `/nodes?dedupe=0` 行：整数 `delay_ms`（含 `availability="timeout"` 与慢节点）必须有非空 `ip`、`country`、`city`、数值 `lat/lon`、`geo_source="measured"`、`geo` 为实测（非 `region:*` 估算）、可解析 `ip_ts/info_ts`；`status.ipq_health.geo` 与节点列表交叉 | 无（只读，不触发刷新/测速/写盘） | 有延迟节点数 = 按 `delay_ms` 为整数统计（不按 `availability` 跳过）；`geo.records == quality_records == 实测 geo_source 节点数 == 有 quality 记录节点数` | 节点页、发布验收、交接产品体验前核对 | 缺 ip/geo/lat/lon/ts、region 估算、timeout 节点漏检、`geo.last_status!=ok`、`failures>0`、`node_failures` 非空、计数交叉不一致 → FAIL 并给原因 | `test_delayed_node_missing_geo_fails_and_timeout_not_skipped`、`test_ipq_health_partial_or_failed_geo_fails` |
| ⑥ | 四类边界②：`ipq_enabled=0` 纯度账本解耦 | `status.settings.ipq_enabled`、`status.ipq_health.enabled`、`ipq_health.geo`、`node_quality`；旧纯度账本 `last_ok_ts/last_run_ts/last_status/failures` 与旧 `quality.score/info_ts` | 本脚本不读不写 `runtime/ipq.json`；只读响应字段验证解耦语义 | `ipq_enabled=0` 时 `ipq_health.enabled=false`、`geo_enabled=true`、`geo.last_run.quality_updated=false`；地理字段照常要求；旧纯度账本/旧记录保留（缺 `info_ts` 仅非延迟旧记录宽容）不算失败 | 节点页、自动测速/来源刷新消费者 | 关闭纯度却仍要求/改写纯度账本当正例或把地理失败放过 → 负例；旧纯度 `last_status=fail/failures>0/last_ok_ts` 旧值保留 → 正例通过；`quality_updated=true` 或 `ipq_health.enabled=true` → FAIL | `test_ipq_disabled_decoupled_positive_keeps_old_purity_ledger`、`test_ipq_disabled_negative_missing_geo_and_ledger_rewrite` |
| ⑦ | 四类边界④：cron 可调度性 | `/sources` 每行 `cron/next_run/last_status`；脚本内置 stdlib 5 段 cron 解析与 12 年可调度性扫描（与 `mihomo_mgr.parse_cron/cron_next_run` 同口径） | 无（只读；不调用保存/导入接口） | `cron=""` ⇒ `next_run` 为 null；`cron` 非空 ⇒ 语法合法、不是 `0 0 31 2 *` 等永不匹配表达式、`next_run` 为数值；`last_status ∈ {never,ok,failed}`（`running`/未知 FAIL） | 来源页/调度器消费者/发布后核对 | `0 0 31 2 *`、`@daily`、6 段、非法字段、合法但 `next_run=null`、空 `cron` 却带 `next_run` → FAIL | `test_cron_schedulability_fail_closed`、`test_cron_valid_expression_passes` |
| ⑧ | 四类边界③：多来源 `diff.analysis` | `/sources` 每行 `last_diff{added_count,removed_count,unchanged_count,analysis{requested,analyzed,failed,status,reason,skipped_budget,skipped_cap}}`；可选顶层 `diff.analysis` 聚合 | 无（只读；不改 `configs/sources.json`） | 每来源 `analysis.requested` 只数自身新增且仍在合并池（`<= added_count`）；`requested==analyzed+failed`；`none` ⇔ requested=0；`ok/partial/fail/error` 与计数一致；若响应带顶层 `diff` 则顶层 `requested/analyzed/failed` 等于各来源之和且自身一致 | 来源页 diff 展示、脚本消费者、调度器回执 | 部分失败/缺 `analysis` 字段/来源复制整批聚合（added_count=0 但 requested>0）/顶层不等于各来源之和 → FAIL；从未刷新 `last_diff=null`（旧记录）宽容 | `test_per_source_diff_analysis_attribution_passes`、`test_per_source_diff_analysis_wrong_attribution_fails` |
| ⑨ | 四类边界①：历史恢复同步 | `/sources` 行 `file_state/file_error/nodes/loaded_count/merged_count` 与顶层 `runtime_node_count/merged_total/count_diff`，`/nodes?dedupe=0` 行数、`status.node_count`；`/api/v1/history/restore` 本身本脚本不调用（只读） | 本脚本不读不写 `configs/sources/**`、`configs/source.yaml`、`runtime/config.yaml`；靠只读视图核恢复后一致性 | 恢复后所有来源 `file_state="ok"`、`file_error=""`、`loaded_count>0`、`sum(merged_count)==runtime_node_count==merged_total==count_diff 0==len(nodes)==status.node_count`；半套来源/缺失文件/加载 0 必红 | 面板历史恢复、来源页/节点页、发布后核对 | 来源文件缺失/不可读、`loaded_count=0`、来源合并数与运行时不一致、reload 后半套状态 → FAIL（本脚本与既有 item 215 守卫互补：本脚本验当前只读一致性，既有测试验写事务回滚） | `test_history_restore_sync_positive_and_half_state_negative` |
| ⑩ | listener / probe / 端口条目基线 | `/api/v1/listeners`（`core_up/listener_ok/listener_unknown/problems/unchecked/skipped/count/listeners/range`）、`/api/v1/portentries`（`range/entries` 每行端口/名称/模式/启用/成员数/alive/listener_ok/listener_state/probe.ok）、`status.port_entries/port_range`；默认基线 `tools/prod_postcheck_baseline.json`（生产只读采样，仅非敏感结构；`--baseline` 覆盖） | 基线文件为新增只读 JSON，不含订阅 URL/token/密码；不写生产 | 基线端口 `22000-22999`、3 条条目 `22001 random3 / 22002 sticky / 22003 specify`（enabled/member_count/listener_state/probe_ok）与 listener 口/状态逐项一致；`alive` 只校验为非负整数且 ≤ 成员数（动态值不钉基线）；`listeners.count==len(listeners)==listener_ok`；`problems/unchecked/listener_unknown/skipped` 全空 | 发布验收、交接产品体验前核对、端口运维 | 基线缺失/非法 JSON/未知字段 → 配置错误 2 且不静默通过；缺路由/缺字段/unknown 状态/条目多缺/端口或名称或 probe 不符 → FAIL | `test_listeners_portentries_baseline_mismatch_fails`、`test_baseline_missing_invalid_unknown_fields` |
| ⑪ | 文档/skill/测试契约 | `.dsh/skills/mihomopool-release/SKILL.md` 发布上线后只读核对改调 `tools/prod_postcheck.py` 并保存输出；`docs/PR_PLAN.md` 每 PR 交付/发布验收补脚本；`docs/API_CONTRACT.md` 链脚本与字段口径；`docs/TEST_PLAN.md` 计数/模块；`tests/test_skill_contract.py` 加 release 关键词 | 文档无状态文件 | release skill 必含 `prod_postcheck.py`；门禁用例只增不删；新增模块入 `tests/run_all.py` | 后续发布轮/检查轮/执行者 | 文档漏改/关键词缺失 → skill 契约测试失败；门禁数字以当轮实际输出为准 | `test_release_skill_requires_isolation_prereq_and_worker_takeover`（`test_skill_contract.py` 扩必填词 `prod_postcheck.py`：改 skill 前红、改后绿） |
| ⑫ | 回滚与风险边界 | 新增文件删除 + revert 文档/skill/测试改动即可完全回滚；无生产代码/部署件/危险区改动 | 不改 `runtime/`、`configs/`、`bin/`、`.env`；无数据迁移 | 回滚后门禁回到基线；不 tag、不发布、不写 NAS | 发布轮/运维 | 若上线后脚本自身断言过严：先记证据区分实现口径 vs 生产现状；不为绿放宽断言（按 spec） | 生产只读实跑（当前 c0e31da healthy/298）与回滚清单验证 |

## 四类边界对照（本批校验口径 + 负例）

| 边界 | 本批落点 | 正例 | 负例（修复前红 → 修复后绿） |
| --- | --- | --- | --- |
| ① 历史恢复同步 | `source_integrity`（随 `sources_counts` 检查） | `file_state=ok`、各来源 `loaded_count>0`、合并数与 `runtime_node_count/status.node_count/len(nodes)` 一致 | 半套恢复（某来源 `file_state=missing`/`loaded_count=0` 或运行时与合并数不一致）→ FAIL |
| ② `ipq_enabled=0` 纯度账本 | `ipq_decoupled` + `geo_delayed` + `geo_health` | 关闭纯度、旧纯度账本保留旧 `last_status/failures/last_ok_ts` 与旧 `quality.score/info_ts` 不判失败；地理字段照常 PASS | 延迟节点缺 geo → FAIL；`geo.last_run.quality_updated=true` 或 `ipq_health.enabled=true` → FAIL |
| ③ 多来源 `diff.analysis` | `source_diff` | 两来源各 `last_diff.analysis` 只统计自身新增；顶层可选 `diff.analysis` 等于各来源之和 | 来源复制整批聚合（`added_count=0` 却 `requested>0`）、缺 `analysis` 字段、顶层不等于各来源之和 → FAIL |
| ④ cron 可调度性 | `cron_schedule` | 空 cron + `next_run=null`、合法 `0 3 * * *` + 数值 `next_run` | `0 0 31 2 *`（语法合法永不匹配）、`@daily`、6 段、`next_run=null`、空 cron 带 `next_run` → FAIL |

> 说明：本批不改 `server.py`/`mihomo_mgr.py`，四类边界在服务端的写路径/事务行为仍由 item 215 的现有守卫覆盖（`tests/test_api.py`/`tests/test_mgr.py`/`tests/test_import_convert.py`，门禁现跑通过）；本批把四类边界作为生产只读 postcheck 的只读不变量新增进 `tools/prod_postcheck.py` 与 `tests/test_prod_postcheck.py`，负例均为构造的假 API 响应，修复前（脚本不存在时）测试红、实现后转绿。

## fixture 设计（`tests/test_prod_postcheck.py`）

- 用 Python stdlib `http.server.ThreadingHTTPServer` 在 `127.0.0.1:0` 起本地假 API（临时端口、临时 baseline 文件、子进程跑真实 `tools/prod_postcheck.py`，不依赖真实网络/生产/DB/主检出未提交文件）。
- 正例 fixture 最小完整：`/health`、`/api/v1/status`（包 `{ok,status}`）、`/api/v1/sources`（两来源 + 顶层计数）、`/api/v1/nodes?dedupe=0`（3 节点：2 个整数延迟实测 geo、1 个无延迟 region 估算）、`/api/v1/listeners`（2 口 ok）、`/api/v1/portentries`（2 条与 baseline 匹配）、临时 baseline JSON；记录所有请求方法/路径/头，断言仅 GET、无写盘、token 不出现在输出。
- 反例逐项：298-vs-23 计数、慢/超时节点缺 ip/geo/lat/lon 或 region 估算、`ipq_health.geo` partial/failed/node_failures、`ipq_enabled=0` 解耦正反例、panel_version commit/source/dirty/缺字段、runtime/core/state_errors/缺字段、health 500/坏 JSON/超时/401、listeners/probe/端口条目基线不符/缺字段/unknown、baseline 缺失/非法/未知字段、canary token 脱敏、profile/field-map 覆盖与未知键、四类边界正反例。

## todo

- [x] 先写 `tests/test_prod_postcheck.py` 并对尚未实现/旧状态跑出红（贴命令与失败输出）
- [x] 实现 `tools/prod_postcheck.py` + 默认 `tools/prod_postcheck_baseline.json` 使正例绿、反例按预期红（断言 fail-closed）
- [x] 四类边界（历史恢复同步 / `ipq_enabled=0` 纯度账本 / 按来源 `diff.analysis` / cron 可调度性）正反例红→绿证据记入 plan/回执
- [x] 更新 `.dsh/skills/mihomopool-release/SKILL.md` 上线后只读核对步骤（调用 `prod_postcheck.py`、env 读 token、不打印 secret、保存输出、与 `listeners-watch.py`/面板/健康检查缺一不可）
- [x] 更新 `docs/PR_PLAN.md`、`docs/API_CONTRACT.md`、`docs/TEST_PLAN.md`；`tests/test_skill_contract.py` 加 release skill `prod_postcheck.py` 关键词（改 skill 前红后绿）
- [x] 新测试模块入 `tests/run_all.py`；三条门禁 + `panel-nodes-smoke` 现跑全绿，记录当轮用例数/检查项/对比度与耗时
- [x] 对本机当前生产只读运行 `tools/prod_postcheck.py`（`--expect-commit c0e31da43f03225a78eef0aa00750ad934a03c91`，默认基线），保存脱敏输出与退出码到本 plan
- [x] 加载 `neat-freak`：文档与代码对齐、清理工作区残留，同步本 plan 加载记录与验证数字
- [x] 提交、推 `origin` 工作分支（不推 master/upstream）、开 PR，发 `mihomopool.check` 事件（含已加载/影响面/红绿/门禁数字/生产实跑）

## 负例红 → 绿证据

1. **新增脚本测试整体红→绿**
   - 红（实现前，`tools/prod_postcheck.py` 尚不存在）：`.venv/bin/python -m unittest tests.test_prod_postcheck -v` → `Ran 22 tests in 1.526s` / `FAILED (failures=72)`，失败信息为 `can't open file .../tools/prod_postcheck.py`（日志 `runs/7536-1/tmp/red_new_tool.log`）。
   - 绿（实现后）：同命令 → `Ran 22 tests in 6.940s` / `OK`（22 条用例含 70+ 分项反例，逐条断言 fail-closed；期间修正 `source_diff` 字段解包后转绿；日志 `green_new_tool.log`）。
2. **release skill 契约守卫红→绿**（先改 `tests/test_skill_contract.py` 加必填词 `prod_postcheck.py`，再改 skill）
   - 红（改 skill 前）：`.venv/bin/python -m unittest tests.test_skill_contract -v` → `Ran 5 tests ... FAILED (failures=1)`，`mihomopool-release 缺必填章节/关键词：prod_postcheck.py`（日志 `red_skill_contract.log`）。
   - 绿（补 release skill 后）：同命令 → `Ran 5 tests in 0.000s` / `OK`；组合 `tests.test_skill_contract tests.test_docs tests.test_architecture` → `Ran 30 tests in 0.405s` / `OK`（日志 `green_skill_contract.log`、`green_docs_skill.log`）。
3. **Mock 失败注入红输出**（本地假 API + 真子进程实际运行 `tools/prod_postcheck.py`；完整输出见 `runs/7536-1/tmp/mock_fail_demo.log`）
   - 298-vs-23：`rc=1` → `FAIL sources_counts 计数不一致 runtime_node_count=298 merged_total=275 sum(启用来源 merged)=298`、`FAIL source_integrity s1 计数违反 merged<=loaded<=nodes（275/23/283）`、`FAIL nodes_counts 节点总数不一致：len(nodes)=3 nodes.node_count=23 status.node_count=23 sources.runtime=298 health.nodes=23`（`10 passed, 3 failed`）。
   - 慢/超时节点缺 geo：`rc=1` → `FAIL geo_delayed delayed=2 不合格=2：n1(ip 为空、country 为空、city 为空、lat 非法、lon 非法、geo_source='region:US' 非实测、geo 缺失/类型非法、ip_ts 缺/…；n2(geo_source='region:HK' 非实测)`、`FAIL geo_health geo/节点计数不一致：geo.records=1 quality_records=1 quality_rows=0 measured_geo_rows=0`。
   - 版本不匹配：`rc=1` → `FAIL version panel_version.commit='000000000000' 不等于期望提交前 12 位 abcdef123456`（`12 passed, 1 failed`）。
   - 四类边界① 历史恢复半套状态：`rc=1` → `FAIL sources_counts 来源 s2 缺 merged 计数`、`FAIL source_integrity s2 file_state='missing'（要求 ok）；s2 loaded_count=None（要求正整数）`。
   - 四类边界② `ipq_enabled=0` 纯度账本被改写：`rc=1` → `FAIL ipq_decoupled ipq_enabled=0 但 geo.last_run.quality_updated=True（地理刷新不得改写纯度账本）`；反例缺 geo 时 `FAIL geo_delayed`；正例保留旧纯度账本/旧 `score`/旧 `info_ts` 缺省按 `ts` 语义通过（见 `test_ipq_disabled_decoupled_positive_keeps_old_purity_ledger`）。
   - 四类边界③ 按来源 `diff.analysis` 错配：`rc=1` → `FAIL source_diff s2 analysis.requested=2 > added_count=0（越出来源自身新增）；顶层 diff.added_count=3 != 各来源之和 2；顶层 diff.analysis.requested=2 != 各来源之和 3；…`；正例两来源各自新增 1/1、顶层 2=1+1 通过。
   - 四类边界④ cron `0 0 31 2 *`：`rc=1` → `FAIL cron_schedule s1 cron 不可调度（0 0 31 2 *）：cron 在可预见范围内没有匹配时刻（永不匹配）：0 0 31 2 *`；合法 `0 3 * * *`/`*/15 * * * *`/`0 0 1 1 0` + 数值 `next_run` 通过。
4. **生产只读实跑（脱敏输出，2026-12-17 15:0x，退出码 0，token grep 0 命中）**
   - 命令：`cd ~/Projects/mihomo-pool && set -a && . ./.env && set +a && python3 tools/prod_postcheck.py --base-url http://192.168.1.4:8006 --expect-commit c0e31da43f03225a78eef0aa00750ad934a03c91`（默认基线 `tools/prod_postcheck_baseline.json`；只读 GET，未写生产）
   - 输出：
     ```text
     PASS health ok=true runtime_ok=true nodes=298
     PASS version source=image commit=c0e31da43f03 dirty=false
     PASS status_runtime runtime_ok=true core_alive=true state_errors=0
     PASS sources_counts runtime_node_count=298 merged_total=298 count_diff=0 sum_enabled_merged=298 rows=2
     PASS source_integrity sources=2 全部 file_state=ok file_error 为空 loaded>0 merged<=loaded<=nodes last_status 合法
     PASS cron_schedule cron 配置=0 empty=2 全部语法合法且可调度 next_run 为数值
     PASS source_diff rows_with_diff=0 total_requested=0
     PASS nodes_counts len(nodes)=298 nodes.node_count=298 status.node_count=298 sources.runtime=298 health.nodes=298 unique_names=298
     PASS geo_delayed delayed=87（含 availability=timeout 的整数延迟节点） ip/geo/经纬度/ip_ts/info_ts 全为实测
     PASS geo_health geo.last_status=ok failures=0 records=178=quality_records=178 measured_nodes=178 node_failures=0
     PASS ipq_decoupled ipq_enabled=0 ipq_health.enabled=false geo_enabled=true geo.last_run.quality_updated=false（旧纯度账本字段不参与判据）
     PASS listeners_baseline listeners=3 全部 ok core_up=true range=22000-22999 baseline 匹配
     PASS portentries_baseline entries=3 与基线一致（端口/名称/模式/成员数/listener/probe） probe_ok=3 status.port_entries=3
     13 passed, 0 failed
     ```
   - 排查记录：首跑因默认基线钉了动态 `alive=3` 而 `FAIL portentries_baseline 条目 22001 alive=2 != 基线 3`；核实 `/api/v1/portentries` 当时 `alive` 随测速时点为 2（members 仍 3），确认 `alive` 是动态测量值、不属结构基线，改为只校验 `0 <= alive <= len(members)` 后复跑全绿；`geo`/计数随时间从 79/164 推进到 87/178 也验证了只读脚本不钉动态测量数、只核结构与交叉一致性。

## 改动清单（实现完成后回填）

- 新增 `tools/prod_postcheck.py`：零依赖 stdlib 只读 GET postcheck，13 项检查（`health/version/status_runtime/sources_counts/source_integrity/cron_schedule/source_diff/nodes_counts/geo_delayed/geo_health/ipq_decoupled/listeners_baseline/portentries_baseline`），逐项 `PASS/FAIL` + 汇总 `N passed, M failed`，exit 0/1/2；profile/field-map 覆盖端点与字段路径、tag-commit 本地映射、token 脱敏、异常不吐 traceback。
- 新增 `tools/prod_postcheck_baseline.json`：默认生产只读基线（端口段 22000-22999、listener 22001-22003 ok、条目 random3/sticky/specify 名称/模式/成员数/listener/probe 状态），不含 URL/token/密码，不钉动态 `alive`。
- 新增 `tests/test_prod_postcheck.py`（22 条）并加入 `tests/run_all.py`（15 模块）：本地 stdlib 假 API + 真子进程，覆盖正例/只读/脱敏/超时/401/坏 JSON/基线/profile/tag 与全部负例及四类边界。
- `tests/test_skill_contract.py`：release skill 必填词新增 `prod_postcheck.py`。
- `.dsh/skills/mihomopool-release/SKILL.md`：新增「上线后只读 postcheck（必做，与隔离 18077 前置并列）」步骤、命令/env/输出保存/失败处理，明确与 `listeners-watch.py`、面板/`/health`/`status` 缺一不可。
- `docs/PR_PLAN.md`、`docs/API_CONTRACT.md`、`docs/TEST_PLAN.md`：补上线后只读 postcheck 交付/验收要求、字段口径链接、960 条/15 模块计数。
- `docs/plan/item217-postcheck.md`（本文件）：影响面清单、四类边界、fixture 设计、红绿证据、生产脱敏输出。
- 未改：`server.py`、`mihomo_mgr.py`、`static/`、`deploy/`、`pipeline.conf`、共享流水线/规则母本、`runtime/`、`configs/`、`bin/`、`.env`；不 tag、不发布、不碰 NAS/生产/危险区。

## 验证结果（2026-12-17，分支 `feat/item-217-postcheck`）

- 门禁（现跑，仓库根 `pipeline.conf` 的 `gate`）：
  - `.venv/bin/python tests/run_all.py` → `Ran 960 tests in 78.611s` / `OK` / `mihomo-pool tests: 960/960 passed`（14+1=15 模块，0 skip；基线 938，新增 22 条）
  - `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域` / `ui-audit: OK`
  - `node tools/contrast-check.mjs` → `42/42 过 4.5:1`
  - 三条一起墙钟耗时：`1m18.831s`
- 面板节点页 smoke：`node tools/panel-nodes-smoke.mjs` → `panel-nodes-smoke: OK · 节点 / 延迟 / 出口 IP / 地理位置 / 状态`（`共 2 行 · 3 个节点`；本轮不改面板代码，仅回归确认）
- 生产只读实跑：`13 passed, 0 failed`，退出码 0（脱敏输出见上；仅 GET，未写生产）
- 文档/契约守卫：`tests.test_skill_contract`、`tests.test_docs`、`tests.test_architecture` 共 30 条全绿；`tools/baseline_stats.py` 复算 `total def test_: 960`、`modules: 15`
- 范围检查：`git diff --name-only origin/master...HEAD` 仅新增/修改 `tools/prod_postcheck.py`、`tools/prod_postcheck_baseline.json`、`tests/test_prod_postcheck.py`、`tests/run_all.py`、`tests/test_skill_contract.py`、`.dsh/skills/mihomopool-release/SKILL.md`、`docs/PR_PLAN.md`、`docs/API_CONTRACT.md`、`docs/TEST_PLAN.md`、`docs/plan/item217-postcheck.md`；无生产代码/部署件/危险区/生成物变化。
- 自主执行依据：`docs/APPROVAL_MATRIX.md` §1「仓库内可逆 PR 自主」（纯新增只读脚本 + 测试/文档/skill，不改生产数据/端口/部署入口/鉴权/API 旧契约；无数据迁移）；回滚方式 = 删除新增的 3 个文件 + revert 文档/skill/测试/run_all 改动，不涉及任何生产状态或数据回滚。
