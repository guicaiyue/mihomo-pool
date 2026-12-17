# item 225：上线后 postcheck 端口条目 probe 基线误把进程内缓存当持久不变量

## 加载记录

- mihomopool-dev → pipeline-dev → leader（分析前）→ neat-freak（交棒前）

> 回执「已加载：…」与本行逐项一致。

## 基线（2026-12-17，基线 `origin/master` `3124f46`）

- 分支：`fix/item-225-postcheck-probe-baseline`（从 `3124f46cbfde6806888c7a9216dcac67a3eb6db9` 切出，只推 `origin`，不推 `master`/`upstream`）。
- 基线量测：`python3 tools/baseline_stats.py` → `total def test_: 973`、`modules: 15`；`tests/test_prod_postcheck.py` 22 条（`.venv/bin/python -m unittest tests.test_prod_postcheck` → `Ran 22 tests` / `OK`）。
- 面板自查/对比度基线：`node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`；`node tools/contrast-check.mjs` → `42/42 过 4.5:1`。
- 根因（2026-12-17 17:38 发布 v2026.12.17-3 实测）：`/api/v1/portentries` 的 `probe` 是进程内内存缓存 `Pool._last_probes`（重启清空、无缓存时返回 `{}`），只由 `POST /api/v1/portentries/probe` 填充；NAS 自动上线只探一条启用条目（实测 22001），新部署后 22002/22003 的 `probe={}` 合法。原 item 217 的 `check_portentries_baseline` 强制每条 `probe.ok` 为 bool 且与基线 `probe_ok:true` 一致，导致发布轮 #7576 误报 `FAIL portentries_baseline entries[1] 缺字段 probe.ok`；另一项 `FAIL geo_health` 是真实生产 partial，不得放宽。

## 用户目标与方案

目标：修好只读 postcheck 的端口条目 probe 判据，让新部署后未 probe 的 `{}` 不再误报，同时真实探测失败/基线要求却缺失/类型错误继续 FAIL，不放宽 listener/name/mode/enabled/成员数/listener_ok/listener_state/status.port_entries 等其他校验，不改 `geo_health`。

方案（一段话）：在 `tools/prod_postcheck.py` 的 `check_portentries_baseline` 中，把 `probe` 缺失（非 dict）仍判 FAIL；`probe.ok` 出现时必须 bool，且 `false` 永远 FAIL；`probe.ok` 缺失仅当 baseline 该条目未声明 `probe_ok` 时合法；baseline 声明 `probe_ok` 时实际必须存在且为 bool 并与之一致。`load_baseline` 把基线条目 `probe_ok` 从必填改为可选（出现必须是 bool，未知字段仍拒）。默认基线只给 22001 保留 `probe_ok:true`（deploy 会探），22002/22003 去掉 `probe_ok` 并更新 `description`。不改 `server.py`/`mihomo_mgr.py`/`deploy/`/`index.html`/`static/`/skill/生产。

## 影响面清单（开工前，逐项列）

| # | 影响面 | 接口/字段/聚合数/文案/刷新路径 | 状态文件与落盘/迁移 | 计数/不变量 | 调用方/消费者 | 失败/空/缺字段/未知/恢复路径 | 对应负例测试（修复前红 → 修复后绿） |
| --- | --- | --- | --- | --- | --- | --- | --- |
| ① | 只读 postcheck 的端口条目 probe 判据 | 不改任何 HTTP 路由/响应/面板文案/刷新路径；只改 CLI `tools/prod_postcheck.py` 的 `check_portentries_baseline` 与汇总文本 | 不读不写 `runtime/`、`configs/`、`.env`；只读 GET 与本地 baseline | `probe` 字段必须存在且为 dict；`probe.ok` 出现必须 bool；`probe.ok=false` 恒 FAIL；`probe.ok` 缺失仅在 baseline 未要求 `probe_ok` 时通过；`probe.ok=true` 计入摘要且不因基线未要求被拒；其他字段校验不变 | 发布轮 `mihomopool-release` 上线后核对、负责人手工复跑 | `probe` 缺字段/null/字符串 → FAIL；`probe.ok` 非 bool → FAIL；`probe.ok=false`（无论基线是否要求）→ FAIL；baseline 要求 `probe_ok:true` 而实际 `probe={}`/缺 `probe.ok` → FAIL；`probe.ok=true` 而 baseline 未要求 → PASS；新部署 22002/22003 `probe={}` 且基线未要求 → PASS | `test_new_deploy_unprobed_entries_pass_without_baseline_probe_ok`、`test_baseline_required_probe_missing_fails`、`test_probe_ok_false_always_fails_even_baseline_optional`、`test_probe_ok_non_bool_and_probe_non_dict_fail`（修复前红 → 修复后绿） |
| ② | 基线文件 schema / 默认基线 | 默认基线 `tools/prod_postcheck_baseline.json`：22001 random3 保留 `probe_ok:true`；22002 sticky / 22003 specify 去掉 `probe_ok`；`description` 说明 probe 是进程内缓存、deploy 只探一条、其他条目由 listeners/listener_state + listeners-watch 覆盖；`load_baseline` 允许条目缺 `probe_ok`（若存在仍须 bool，未知字段/类型错仍配置错误 2） | 只读本地 JSON，不落盘不改写；不触 `runtime/`/`configs/`/`configs/sources/` | 默认基线端口集合/listener 集合/条目名称/模式/成员数/listener 状态不松；只有 `probe_ok` 由必填变可选；300 等未知字段仍拒 | 发布轮/检查轮/手工复跑者 | 基线缺 `probe_ok` 合法；`probe_ok` 非 bool → exit 2；未知字段 → exit 2；基线缺失/坏 JSON → exit 2 | `test_default_baseline_only_requires_probe_ok_for_deploy_probed_entry`、`test_baseline_probe_ok_schema_optional_but_typed`（修复前红 → 修复后绿） |
| ③ | 计数 / 不变量 | 退出码 0=全过/1=检查失败/2=配置错误；输出逐项 `PASS/FAIL` 与 `N passed, M failed`（仍为 13 项检查） | 无 | 端口条目集合/名称/模式/enabled/成员数/alive≤成员数/listener_ok/listener_state/status.port_entries 全部保持原校验；`okCount` 仅统计实际 `probe.ok=true` 的条目（摘要展示用，不改变通过条件） | 发布验收、手工核对 | 缺条目/多条目/名称或模式/成员数/listener/status 计数不符 → 仍 FAIL，不因本次 schema 放宽而放过 | 既有 `test_listeners_portentries_baseline_mismatch_fails` 全保留且仍红；`test_default_baseline_only_requires_probe_ok_for_deploy_probed_entry` 覆盖 22002 probe.ok=false 仍红 |
| ④ | 调用方 / 消费者 | 发布 skill 命令/参数不变（`--baseline tools/prod_postcheck_baseline.json`）；错误信息仍可读、不泄露 token | 无 | 只读 GET 请求集合与脱敏行为不变 | `mihomopool-release`、负责人、未来 CI | 坏响应/401/超时/缺字段仍 fail-closed | 既有 `test_positive_fixture_passes_and_read_only`、`test_token_not_in_output_or_error`、`test_health_failures` 等全保留 |
| ⑤ | 四类边界① 历史恢复同步 | `/api/v1/sources` 与节点数一致性校验（`sources_counts`/`source_integrity`/`nodes_counts`）本次不改；只读 postcheck 仍靠视图核恢复后一致 | 不读写 `configs/sources/**`、`configs/source.yaml`、`runtime/config.yaml` | 恢复后 `file_state=ok`、`loaded_count>0`、`sum(merged)==runtime_node_count==len(nodes)` 等不变量不变 | 面板历史恢复/来源页/发布后核对 | 半套恢复/缺文件/运行时与合并数不一致仍 FAIL | 既有 `test_history_restore_sync_positive_and_half_state_negative` 保留并复跑绿（修复前后均绿，证明未连带放宽） |
| ⑥ | 四类边界② `ipq_enabled=0` 纯度账本 | `ipq_decoupled`/`geo_delayed`/`geo_health` 本次不改；`geo_health` 断言一条不松 | 不读写 `runtime/ipq.json`；只读响应 | `ipq_enabled=0` 时 `geo.last_run.quality_updated=false`、旧纯度账本字段不参与判据、旧 `info_ts` 缺失按 `ts` 语义保留；`geo_health` 仍要求 `last_status=ok/failures=0/records==quality_records==实测节点数` | 节点页/自动测速/来源刷新消费者 | 旧纯度账本正例仍 PASS；`quality_updated=true`、`enabled_flag` 不一致、`geo_health` partial/failed 仍 FAIL | 既有 `test_ipq_disabled_decoupled_positive_keeps_old_purity_ledger`、`test_ipq_disabled_negative_missing_geo_and_ledger_rewrite`、`test_ipq_health_partial_or_failed_geo_fails` 保留并复跑绿 |
| ⑦ | 四类边界③ 多来源 `diff.analysis` | `source_diff` 本次不改；每来源只统计自身新增、顶层等于各来源之和/部分失败按来源归属 | 不读写 `configs/sources.json` | 每来源 `requested<=added_count`、`requested==analyzed+failed`、`status/none` 一致性；顶层 `added/removed/unchanged/requested/analyzed/failed` = 各来源之和 | 来源页 diff 展示/脚本消费者 | 错配/缺字段/顶层 ≠ 各来源之和仍 FAIL；`last_diff=null` 旧记录仍宽容 | 既有 `test_per_source_diff_analysis_attribution_passes`、`test_per_source_diff_analysis_wrong_attribution_fails` 保留并复跑绿 |
| ⑧ | 四类边界④ cron 可调度性 | `cron_schedule` 本次不改；`0 0 31 2 *` 等语法合法但永不匹配表达式仍 FAIL | 不读写 `configs/sources.json` | 空 cron 且 `next_run=null` 合法；非空 cron 必须可调度且 `next_run` 为数值；`last_status` 合法枚举 | 来源页/调度器消费者/发布后核对 | `0 0 31 2 *`、`@daily`、6 段、非法字段、空 cron 带 `next_run` 仍 FAIL | 既有 `test_cron_schedulability_fail_closed`、`test_cron_valid_expression_passes` 保留并复跑绿 |
| ⑨ | 文档 / 测试计数 / 历史记录 | `docs/TEST_PLAN.md` 模块数与合计数、`docs/API_CONTRACT.md` 补 item 225 说明、`docs/PR_PLAN.md` 补 postcheck probe 基线口径、`README.md` 补默认基线条目说明；新增本 plan | 无状态文件；不改 `runtime/`/`configs/`/`bin/`/`.env`/skill/生产/部署件 | 门禁用例只增不删、0 skip；`run_all.py` 模块数仍 15；`ui-audit`/contrast 不因文档变化变红 | 后续开发/检查/发布轮 | 文档链接坏/计数与实测不符 → 检查轮会指出；文档以当轮实测为准 | 门禁现跑全绿；`tests.test_docs` 复跑绿 |
| ⑩ | 回滚与风险边界 | 回滚仅需 revert 本次 commit（工具/基线/测试/文档/plan） | 无生产状态/数据迁移；不碰 `runtime/`、`configs/`、`bin/`、`.env`、生产/NAS；不 tag 不发布 | 回滚后回到 973 条基线；行为回到旧 probe 必填逻辑 | 发布轮/运维 | 若复跑生产仍有真实 `geo_health` FAIL，不放宽该断言；只在合并/发布后由 Home 复跑确认 | 生产只读复跑说明写入本 plan；开发轮不改生产 |

## 四类边界对照（本批口径）

| 边界 | 本批落点 | 正例 | 负例（修复前红 → 修复后绿） |
| --- | --- | --- | --- |
| ① 历史恢复同步 | `sources_counts`/`source_integrity`/`nodes_counts`（不改，保留回归） | 恢复后 file_state=ok、loaded/merged 与 runtime/status/nodes 一致 | 半套恢复（file_state=missing/loaded=0/运行时与合并数不一致）→ FAIL |
| ② `ipq_enabled=0` 纯度账本 | `ipq_decoupled`/`geo_delayed`/`geo_health`（不改，保留回归） | 旧纯度账本保留旧 `last_status/failures/last_ok_ts` 与旧 `quality.ts` 语义不判失败；地理字段照常 PASS | 延迟节点缺 geo → FAIL；`quality_updated=true`/`enabled` 不一致/`geo_health` partial → FAIL |
| ③ 多来源 `diff.analysis` | `source_diff`（不改，保留回归） | 两来源各自只统计自身新增、顶层等于各来源之和 | 错配归属/缺字段/顶层不等于各来源之和 → FAIL |
| ④ cron 可调度性 | `cron_schedule`（不改，保留回归） | 空 cron + next_run=null；合法表达式 + 数值 next_run | `0 0 31 2 *` 等永不匹配表达式/非法/6 段 → FAIL |

> 本批只改只读 postcheck 的端口条目 probe 判据/默认基线/测试/文档，不触碰生产代码、写路径事务与危险区；四类边界相关既有守卫全部保留并复跑。

## fixture 与新增测试设计（`tests/test_prod_postcheck.py`）

- 正例：baseline 仅 22001 含 `probe_ok:true`，22002 无 `probe_ok`；模拟新部署 `22001 probe.ok=true`、`22002 probe={}` → 13/13 通过且 `PASS portentries_baseline`。
- 反例：
  1. baseline 含 `probe_ok:true` 但实际 `probe={}` / 缺 `probe.ok`（`probe={"ms":100}`）→ FAIL `portentries_baseline`；
  2. baseline 未要求 `probe_ok` 但实际 `probe.ok=false` → FAIL；baseline 要求且 `probe.ok=false` → FAIL；
  3. `probe.ok` 非 bool（字符串/整型/None）→ FAIL；`probe` 非 dict（None/字符串/数组）或 `probe` 字段缺失 → FAIL；
  4. baseline 条目 `probe_ok` 非 bool → exit 2 `FAIL baseline`；未知字段仍 exit 2；条目缺 `probe_ok` 合法；
  5. 默认基线集成：用真实 `tools/prod_postcheck_baseline.json` + 3 条生产结构 fixture，22002/22003 `probe={}` → PASS；再把 22002 `probe.ok=false` → FAIL。

## todo

- [x] 先写新增负例/正例测试并跑出修复前红（贴命令与失败输出）
- [x] 改 `tools/prod_postcheck.py`：`check_portentries_baseline` 判据 + `load_baseline` 可选 `probe_ok` + 摘要文本
- [x] 改 `tools/prod_postcheck_baseline.json`：22001 保留 `probe_ok:true`，22002/22003 去掉，更新 `description`
- [x] 跑新增测试转绿 + 既有 22 条保留全绿（0 skip）
- [x] 更新 `docs/TEST_PLAN.md`、`docs/API_CONTRACT.md`、`docs/PR_PLAN.md`、`README.md` 相关说明/计数
- [x] 现跑三条门禁（`gate` 原命令）+ `node tools/panel-nodes-smoke.mjs`，记录当轮输出
- [x] 加载 `neat-freak`：文档/plan/工作区对齐，回填加载记录与验证数字
- [x] 提交并推 `origin` 工作分支（不推 master/upstream）、开 PR，发 `mihomopool.check` 事件

## 负例红 → 绿证据（实现后回填）

1. **修复前红**（先写新增 6 条测试，未改 `tools/prod_postcheck.py` / 默认基线）：
   - 命令：`.venv/bin/python -m unittest -v tests.test_prod_postcheck.TestProdPostcheck.test_new_deploy_unprobed_entries_pass_without_baseline_probe_ok tests.test_prod_postcheck.TestProdPostcheck.test_baseline_required_probe_missing_fails tests.test_prod_postcheck.TestProdPostcheck.test_probe_ok_false_always_fails_even_baseline_optional tests.test_prod_postcheck.TestProdPostcheck.test_probe_ok_non_bool_and_probe_non_dict_fail tests.test_prod_postcheck.TestProdPostcheck.test_baseline_probe_ok_schema_optional_but_typed tests.test_prod_postcheck.TestProdPostcheck.test_default_baseline_only_requires_probe_ok_for_deploy_probed_entry`
   - 输出：`Ran 6 tests in 0.904s` / `FAILED (failures=11)`（日志 `runs/7580-1/tmp/red_item225.log`）。典型失败：
     - baseline 缺 `probe_ok`（新部署 22002 `probe={}` 场景）：`FAIL baseline 基线 port_entries[1] 字段不符合约定` / `0 passed, 1 failed`（schema 强制 `probe_ok`）；
     - 默认基线仍要求 22002/22003 `probe_ok:true`：`AssertionError: 'probe_ok' unexpectedly found in {'port': 22002, ... 'probe_ok': True}`；
     - 其余子例因基线 schema 先报 `FAIL baseline` 而未进入 `portentries_baseline` 判据（`assert_fail` 找不到 `FAIL portentries_baseline`）。
   - 说明：`test_baseline_required_probe_missing_fails` 是保留行为反例（旧实现已会把 `probe={}` 判 FAIL，修复前后都预期 `FAIL portentries_baseline`），用于钉住“基线要求 `probe_ok` 却缺 `probe.ok` 不得被本次修复放过”。
2. **修复后绿**（改 `tools/prod_postcheck.py` + 默认基线后）：
   - 命令：`.venv/bin/python -m unittest -v tests.test_prod_postcheck`
   - 输出：`Ran 28 tests in 8.800s` / `OK`（日志 `runs/7580-1/tmp/green_item225.log`；原 22 条保留 + 新增 6 条，0 skip）。
   - 覆盖：新部署 `22002 probe={}` + 基线无 `probe_ok` → 13/13 PASS（摘要 `probe_ok=… 未probe=…`）；基线要求 `probe_ok:true` 但实际 `probe={}`/`probe={"ms":100}` → FAIL；`probe.ok=false` 在基线可选/必填两种下均 FAIL；`probe.ok` 字符串/整型/None、`probe` 为 None/字符串/数组/缺字段均 FAIL；基线 `probe_ok` 非 bool → exit 2 `FAIL baseline`，未知字段仍 exit 2；默认基线真实文件集成（22001 有 `probe_ok:true`、22002/22003 无）下 3 条生产结构 fixture 通过，22002 `probe.ok=false` 仍 FAIL。
3. **四类边界回归**（既有测试保留并随模块复跑）：
   - `test_history_restore_sync_positive_and_half_state_negative`、`test_ipq_disabled_decoupled_positive_keeps_old_purity_ledger`、`test_ipq_disabled_negative_missing_geo_and_ledger_rewrite`、`test_ipq_health_partial_or_failed_geo_fails`、`test_per_source_diff_analysis_attribution_passes`、`test_per_source_diff_analysis_wrong_attribution_fails`、`test_cron_schedulability_fail_closed`、`test_cron_valid_expression_passes` 均在上述 `Ran 28 tests ... OK` 中断言通过；`geo_health` 一条断言未放宽。

## 改动清单（实现完成后回填）

- `tools/prod_postcheck.py`：`load_baseline` 将 `port_entries[*].probe_ok` 从必填改为可选（存在须 bool，未知字段/其余字段仍严格）；`check_portentries_baseline` 仍要求 `probe` 存在且为 dict、`probe.ok` 出现须 bool、`probe.ok=false` 恒 FAIL、基线未要求 `probe_ok` 时缺 `probe.ok` 合法、基线要求时缺仍 FAIL；摘要新增 `未probe=` 计数；其余 listener/name/mode/enabled/成员数/alive≤成员数/listener_ok/listener_state/status.port_entries 校验不变。
- `tools/prod_postcheck_baseline.json`：22001 random3 保留 `probe_ok:true`；22002 sticky / 22003 specify 去掉 `probe_ok`；`description` 说明 probe 是进程内缓存、deploy 只探一条、22002/22003 由 listeners/listener_state + `tools/listeners-watch.py` 覆盖。
- `tests/test_prod_postcheck.py`：原 22 条全保留，新增 6 条（新部署正例、基线要求缺失、`probe.ok=false` 恒红、非 bool/非 dict、基线 schema 可选但带类型、默认基线集成），共 28 条。
- `docs/TEST_PLAN.md`：`tests/test_prod_postcheck.py` 计数 28、总计 979，补 item 225 描述。
- `docs/API_CONTRACT.md`：新增 item 225 条目说明（仅只读工具/基线/测试/文档，不改路由/契约）。
- `docs/PR_PLAN.md`：上线后只读 postcheck 条目补 probe 基线口径与 item 225 plan 指针。
- `README.md`：「注意」补一条默认基线条目 probe 口径。
- `docs/plan/item225-postcheck-probe-baseline.md`（本文件）：影响面、四类边界、红绿、门禁数字。
- 未改：`server.py`、`mihomo_mgr.py`、`deploy/`、`index.html`、`static/`、`.dsh/skills/`、`runtime/`、`configs/`、`bin/`、`.env`；不 tag、不发布、不碰生产/危险区。

## 验证结果（实现后回填）

- 三条门禁（仓库根 `pipeline.conf` 的 `gate` 原命令，现跑）：
  - `.venv/bin/python tests/run_all.py` → `Ran 979 tests in 87.606s` / `OK` / `mihomo-pool tests: 979/979 passed`（15 模块，0 skip；基线 973，新增 6 条）。
  - `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域` / `ui-audit: OK`。
  - `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。
  - 组合退出码 `GATE_RC=0`（日志 `runs/7580-2/tmp/gate_item225.log`）。
- 面板节点页 smoke：`node tools/panel-nodes-smoke.mjs` → `panel-nodes-smoke: OK · 节点 / 延迟 / 出口 IP / 地理位置 / 状态`、`testAll OK`、`runNodeTest OK`、`conflict OK`（本轮不改面板代码，仅回归确认）。
- 文档/契约守卫随门禁通过（`tests/test_docs.py`、`tests/test_skill_contract.py`、`tests/test_architecture.py` 均在 979 条内）。
- `python3 tools/baseline_stats.py` → `test_prod_postcheck.py: 28` / `total def test_: 979` / `modules: 15`。
- 范围检查：`git diff --name-only origin/master...HEAD` 仅 `tools/prod_postcheck.py`、`tools/prod_postcheck_baseline.json`、`tests/test_prod_postcheck.py`、`docs/TEST_PLAN.md`、`docs/API_CONTRACT.md`、`docs/PR_PLAN.md`、`README.md`、`docs/plan/item225-postcheck-probe-baseline.md`；无生成物/运行态/生产/部署件改动。
- 生产复跑说明（开发轮不改生产；合并前后由 Home / 发布轮只读复跑）：`cd ~/Projects/mihomo-pool && set -a && . ./.env && set +a && python3 tools/prod_postcheck.py --base-url http://192.168.1.4:8006 --expect-commit 3124f46cbfde6806888c7a9216dcac67a3eb6db9`；预期 `portentries_baseline` 对 22002/22003 未 probe 给 PASS（摘要 `未probe=2` 或按实际点击「测通」情况），实际 `probe.ok=false`/基线要求缺失仍 FAIL；`geo_health` 是生产真实 partial，不在本修复放宽，待生产地理自愈后复跑 13/13 以完成 item 224 验收。
