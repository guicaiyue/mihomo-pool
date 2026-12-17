# M2-1 Store / 迁移 / 导出基础（item 230，不切运行时）

## 0. 目标与边界

- **目标**：按 `docs/STATE_MIGRATION_MATRIX.md`、ADR 0001/0003/0004 落 SQLite schema v1、
  migration framework、repository 层、events/decisions、WAL/权限/备份恢复、
  `legacy_export`（secret/source_meta/local/last_delays mtime/ipq/.prune-state + sources/settings/
  entries/disabled/chains）、downgrade manifest、回滚检测与推荐恢复入口。
- **不切运行时**：不接 `server.py`/路由、不改 `mihomo_mgr.py`/`index.html`/`static/`/`deploy/`/
  `Dockerfile`/`pipeline.conf`/`runtime/`/`configs/`；不删旧状态文件；不 tag、不发布、不碰 v4。
- **并行边界**：只在 `mihomo_pool/__init__.py` 与 `mihomo_pool/adapters/store/` 新增自己的模块，
  不创建 M1-1 的 runtime/web/domain 文件；不碰 M4-1 前端文件。
- **依赖**：仅 stdlib（sqlite3/ssl 等）+ 既有环境；不新增第三方依赖、不改 Dockerfile/入口。
  本机实测：`/home/xirizhi/Projects/mihomo-pool/.venv/bin/python` 为 3.14.10，`sqlite3` 3.54.1 可用。

## 1. 加载记录（与交棒回执「已加载」一致）

- `mihomopool-dev`（项目开发流程与影响面/负例红线）
- `pipeline-dev`（四段流程、红→绿、收尾/交棒协议）
- `leader`（分析第一步：目标/验收/todo）
- `neat-freak`（交棒前文档/工作区收尾；实现收尾时加载）

## 2. 基线与门禁实测

- 基线 SHA：`9722daaa86b973d240703096fe59b1068c0574b0`；分支 `refactor/m2-1-store-foundation`。
  （返工轮的实际 head/门禁数字见 §9.2–§9.3；本节是首轮开发时的基线快照。）
- worktree 无 `.venv`/`bin/mihomo`：按任务书用主检出 venv Python，并在本地（gitignored）软链
  `bin/mihomo`；不提交。基线门禁现跑：
  - `tests/run_all.py`：`Ran 992 tests in 80.630s` / `OK` / `mihomo-pool tests: 992/992 passed`
  - `node tools/ui-audit.mjs`：`52 pass / 0 warn / 0 fail · 14 项检查域` / `ui-audit: OK`
  - `node tools/contrast-check.mjs`：`42/42 过 4.5:1`
  - `node tools/panel-nodes-smoke.mjs`：`panel-nodes-smoke: ... OK`（3.265s）

## 3. 影响面清单

### 3.1 受影响的接口 / 字段 / 聚合数 / 文案与刷新路径

- **HTTP 路由 / API 响应 / 面板文案**：无变化（不接 `server.py`、不改路由与现有视图）。
- 新增内部模块接口（供 M2-2..M2-6 使用）：
  - `mihomo_pool.adapters.store.paths.StatePaths`：旧/新文件路径解析。
  - `StateStore`：schema 校验/迁移、WAL/权限、`BEGIN IMMEDIATE` 事务（可重入 savepoint）、
    只读连接、`checkpoint`、export generation/outbox。
  - `StoreRepositories`：settings / secrets / local identity / source_meta / port_entries /
    node_overrides(disabled) / node_chains / last_delays / ipq 三缓存 / sources 索引 /
    events / decisions / export_state / entry_policy_state / probe_samples。
  - `migrate_legacy_state`、`startup_step`、`detect_rollback`、`recover_after_rollback`。
  - `LegacyExporter` / `export_legacy_state`：旧格式文件导出、manifest 最后原子落盘、mtime 语义。
  - `backup_legacy_state` / `backup_database` / `restore_database`。
- **调用方**：当前无运行时调用方；仅新增测试 + 后续 M2-2..M2-6 接入。

### 3.2 状态文件与落盘 / 迁移

- 新库：`runtime/state.sqlite3`（WAL/SHM 权限 `0600`；`runtime/` 目录 `0700`），schema v1。
- 新 manifest：`runtime/legacy-export-manifest.json`（最后落盘；自身不计入 `files` hash 列表，
  纳入备份/文件清单）。
- 迁移旧文件 -> SQLite：`runtime/settings.json`、`runtime/local.json`、`runtime/secret`（非 JSON）、
  `runtime/source_meta.json`、`runtime/port_entries.json`（wrapper/bare list）、
  `runtime/disabled_nodes.json`、`runtime/node_chains.json`、`runtime/last_delays.json`、
  `runtime/ipq.json`、`configs/sources.json`；检查 `configs/sources/<id>.yaml` 存在性但保留文件；
  `configs/history/.prune-state.json` 保持文件唯一权威（DB 不写、不双写，仅备份/导出/清单/校验）。
- 备份：迁移前 `runtime/legacy-state-backup/<timestamp>/`（目录 `0700`、文件 `0600`，保留相对路径；
  manifest 存在时一并备份）；DB 备份/恢复用 sqlite backup API + 原子替换。
- 写盘：迁移先写临时 DB 单事务导入 + 校验计数/身份/secret/时间戳，校验通过后原子替换最终 DB；
  旧文件导出逐文件 tmp+fsync+replace，manifest 最后；失败保留备份/pending/outbox，不静默丢证据。
- 坏旧文件：挪 `<name>.broken-<ts>`（原字节证据）+ `state_errors` 等价记录/事件；`secret` 非 JSON
  正常，空/缺失生成并留证据/事件；损坏/空 DB 挪 `.broken-<ts>` 并 fail-closed，不重建 uuid/secret。

### 3.3 计数 / 不变量

- 迁移后表计数 = 输入归一后的计数（settings 键数、entries、disabled、chains、delays、ipq 三键、
  sources 行数）；身份 uuid/path 与 secret 原值必须等于旧文件（除非旧文件坏缺，此时有证据/事件）。
- `last_delays` 批次时间 = 旧文件 mtime（getmtime 失败/空 -> `None`，不写 0）；导出时未变化
  不重写文件或用 `os.utime` 固定为测量时间；`"x"` 不丢、不当 0/NULL。
- `secret` 导出非 JSON 逐字节一致、0600、不轮换；`source_meta` 的 `imported_ts/imported_at`
  不被改成导出时刻；`ipq` 导出三顶层完整且旧记录补 `score_parts/sources` 语义不丢字段。
- `export_generation` 单调递增；有 pending/outbox 时启动先重试导出、不进入回滚重导入；
  导出成功才清 pending、删 <=generation outbox；manifest 的 `files` 不含 manifest 自身。
- 回滚检测：hash/size 全等 = normal；仅缺失/多出 = 诊断不自动删/清；manifest 完整且 hash 不一致
  且无 pending = `rollback_detected`（推荐 `reimport_from_legacy`，先备份 DB）；未知/更新
  schema 或 manifest 版本高于支持 = fail-closed。

### 3.4 失败 / 空 / 缺字段 / 未知 / 恢复路径

- 无 DB 无旧状态：初始化空 schema，不伪造 identity/secret/last_delays_ts/manifest 文件。
- 缺键：settings 缺键回 `DEFAULT_SETTINGS`；local 缺 `cf_base` 按空串；source_meta 缺字段按
  可换算时间/None；sources 缺调度字段补默认（不编时间/0）；ipq 缺三键任一按空缓存。
- 旧 wrapper：port_entries 接受 `{entries:[...]}` 与裸数组（去重、非法丢弃、按端口排序）；
  node_chains 接受 `{"chains":{...}}` 与裸映射；disabled 非数组按空处理并留坏状态证据。
- 坏/空/半写旧文件：挪 `.broken-<ts>` + 证据记录，继续按空/默认迁移（与既有运行时读坏文件语义
  一致）；本 PR 在测试里钉住。损坏/0 字节/半写 DB / 未知更新 schema：fail-closed 拒绝、不覆盖。
- 导出失败：记录 export_state.last_error + outbox attempts，pending 不清；重试成功确认 generation；
  无 pending 再导出为 `up_to_date` 不写盘（幂等）。
- 回滚后再升级：`detect_rollback` 返回可测决策入口；`recover_after_rollback` 实现 ADR 推荐
  策略（备份当前 DB -> 严格以旧 JSON 重新导入 -> 写事件/新 manifest）；解码/校验失败 fail-closed。

### 3.5 负例测试（先红后绿）

测试文件：`tests/test_store_migration.py`（新增，接入 `tests/run_all.py` 模块列表）。
覆盖矩阵：

1. schema v1 表/WAL/目录与 WAL/SHM/DB 权限 `0600`/checkpoint/只读连接；
2. 未知 schema 版本拒绝且不改写 DB；migration checksum 篡改拒绝；重复迁移幂等；
3. 损坏/0 字节 DB fail-closed + `.broken-<ts>` 证据、不重建 identity/secret；
4. 全旧文件 fixture 迁移（含 `.prune-state` 文件权威、sources 文件存在/缺失、events/decisions、
   manifest、备份 0600）+ 重复迁移幂等；
5. 缺失旧状态初始化空 DB（不伪造时间/身份/secret）；
6. 损坏/空/半写/坏类型旧文件 -> `.broken-*` 证据 + state_errors/事件 + 继续安全默认；
   `secret` 非 JSON 正常读取；`disabled_nodes.json` 非数组报告坏状态；
7. 旧 wrapper/缺键（entries wrapper/bare、chains wrapper/bare、settings 缺键、local 缺 cf_base、
   ipq 缺键/旧记录、sources 缺调度字段、last_delays `"x"`/非法类型）；
8. `last_delays` mtime 语义（导入 mtime、导出一致不重写/utime、更新后改 mtime、`"x"` 不丢）；
9. 备份恢复：旧状态备份（0600/相对路径/manifest 包含）与 DB backup/restore round-trip；
10. 导出 retry 幂等 + outbox/pending 语义 + 崩溃点（文件写完 manifest 未写）+ manifest 最后落盘；
11. 导出 round-trip 旧格式（secret 非 JSON/0600、local 六键与端口覆盖、source_meta 不改导入时间、
    ipq 三键、entries/disabled/chains/settings/sources、`.prune-state` 不改写/可导出到镜像）；
12. 回滚检测（normal / pending 优先重试 / 旧文件被改 rollback_detected / 缺失 diagnostic /
    多出 diagnostic / manifest 缺失/损坏/更新版本 fail-closed / 推荐策略恢复 + 坏文件回滚
    fail-closed 且 DB 有备份）；
13. events/decisions 追加、保留期清理与脱敏（secret/ipq_ipapi_key/cf_base/host/url）；
14. `test_architecture.py` 未来包守卫自动覆盖新包（模块 ≤1000、函数 ≤80、无 import 副作用、
    依赖方向）；同步 `tests/fixtures/state_files_snapshot.json` 的新状态文件名（`state.sqlite3`、
    `legacy-export-manifest.json`）并说明。同时修复守卫自身的 bug：`ast.Import` 节点误读
    `node.level` 会让任何新包文件在依赖方向检查里直接 `AttributeError`；只把该分支限定为
    `ast.ImportFrom`，未删弱任何断言。

红→绿记录：

- **红**（先写测试，未实现时运行）：
  - 命令：`/home/xirizhi/Projects/mihomo-pool/.venv/bin/python -m unittest tests.test_store_migration -v`
  - 结果：
    ```text
    ERROR: test_store_migration (unittest.loader._FailedTest.test_store_migration)
    ImportError: Failed to import test module: test_store_migration
    ...
    from mihomo_pool.adapters.store import (
    ModuleNotFoundError: No module named 'mihomo_pool'
    Ran 1 test in 0.000s
    FAILED (errors=1)
    ```
    说明：测试先落盘，包/模块尚未实现，按预期红。
- **绿**（实现后）：
  - `tests/test_store_migration.py`：`Ran 23 tests in 0.143s` / `OK`
  - `tests/test_architecture.py`：`Ran 17 tests in 0.323s` / `OK`
  - 全量 `tests/run_all.py`：`Ran 1015 tests in 80.812s` / `OK` /
    `mihomo-pool tests: 1015/1015 passed`（0 skip；基线 992 + 新增 23）
  - `node tools/ui-audit.mjs`：`52 pass / 0 warn / 0 fail · 14 项检查域` / `ui-audit: OK`
  - `node tools/contrast-check.mjs`：`42/42 过 4.5:1`
  - `node tools/panel-nodes-smoke.mjs`：`panel-nodes-smoke: OK`（节点/延迟/出口 IP/地理/状态）
    + `testAll OK` + `runNodeTest OK` + `release OK` + `conflict OK`

## 4. Todo

- [x] 写 `tests/test_store_migration.py`（先红），接入 `tests/run_all.py`
- [x] 实现 `paths/atomic/errors/redact/normalize` 基础
- [x] 实现 `schema.py` migration framework + schema v1
- [x] 实现 `store.py`（WAL/权限/事务/只读连接/checkpoint/corruption/export state）
- [x] 实现 `repositories.py`（各状态 repo + events/decisions + retention/redaction）
- [x] 实现 `backup.py`（旧状态备份/DB backup/restore/quarantine）
- [x] 实现 `legacy_import.py`（全部旧文件解析/备份/临时 DB 事务/校验/幂等）
- [x] 实现 `manifest.py` + `legacy_export.py`（导出/manifest 最后/mtime/outbox/retry）
- [x] 实现 `startup.py`（启动决策 + 回滚检测入口 + 推荐恢复）
- [x] 更新 `tests/fixtures/state_files_snapshot.json`（新文件名）
- [x] 全量门禁 + 前端门禁 + `git diff --name-only` 边界证明；写 plan 实测数字
- [x] `neat-freak` 收尾对齐文档/工作区
- [x] 返工轮（§9）：独立检查 2 BLOCKER + 3 MAJOR + MINOR 逐条修复 + 17 条新负例红→绿

## 5. 回滚方式

- 单 PR 可逆：`git revert <merge>` 即可；旧状态文件不被删除、`runtime/`/`configs/`/`server.py`/
  `mihomo_mgr.py` 未改；M2-1 不接运行时，合并不影响生产默认读路径。
- 若后续 M2-6 接入迁移，可按 ADR 0004 用 `runtime/legacy-state-backup/<ts>/` 与旧镜像
  `MPOOL_TAG` 回滚。

## 6. 自主执行依据 / 未触 danger 证明

- 依据 `docs/APPROVAL_MATRIX.md` §1：M2-1 属仓库内可逆 PR、不切换默认行为/不触生产数据/端口/
  部署入口/鉴权/API 旧契约；按 `docs/PR_PLAN.md` M2-1 行由 dev/check/merge 完成。
- danger 区未触：不改 `runtime/config.yaml`、`deploy.sh`、`start.sh`/`stop.sh`、NAS compose/.env/
  `MPOOL_TAG`、不删 `configs/sources`/`configs/history`/`runtime/port_entries.json`/
  `runtime/disabled_nodes.json`、不改登录门禁/`MPOOL_TOKEN`、不改 `bin/mihomo` 升级；不新建生产
  runtime/configs 状态文件（测试只用 `tempfile.TemporaryDirectory`；本地软链 `bin/mihomo` 仅门禁用且
  gitignored）。

## 7. 未决 / 后续（不在 M2-1 做假实现）

- 运行时接入（`mihomo_mgr.py`/`server.py`/路由/默认后端切换）属 M2-2..M2-6；
- 单 `configs/source.yaml` 收编为来源行/文件（`_ensure_sources_migrated` 语义）属 M2-3；
- `configs/sources/*.yaml` 内容文件刷新/HA 指纹索引与 `source.yaml` 派生产物属 M2-3；
- `node_health` 状态机/策略、`probe_samples` 完整采集接入属 M3/M2-4（本 PR 已落表与基础清理/接口）；
- NAS 镜像 `sqlite3`/WAL 预检与真实生产迁移演练属 M2-6；
- 停写/退场 `legacy_export`、清旧文件、删旧数据需另行审批。

## 8. 收尾回执（与 worker_done 一致）

- 已加载 skill：`mihomopool-dev`、`pipeline-dev`、`leader`、`neat-freak`。
- 新增/修改：`mihomo_pool/` 新包 18 个模块共 3064 行（最大 `legacy_import.py` 442 行、
  `repos_state.py` 549 行，均 ≤1000 行；函数均 ≤80 行）；`tests/test_store_migration.py`
  23 个用例；`tests/run_all.py` 接入新模块；`tests/fixtures/state_files_snapshot.json`
  增补 `state.sqlite3`、`legacy-export-manifest.json`；`tests/test_architecture.py`
  修复守卫 `Import` 节点 bug；本计划文档。
- 红→绿：先写测试时 `ModuleNotFoundError: No module named 'mihomo_pool'`（1 error）；
  实现后 `23 tests OK`、全量 `1015/1015 passed`（80.812s，0 skip），前端三项门禁全过。
- 边界证明：未修改 `server.py` / `mihomo_mgr.py` / `index.html` / `static/` /
  `tools/panel-*` / `deploy*` / `Dockerfile` / `pipeline.conf` / 提交 `runtime/` 或
  `configs/` / `bin/mihomo`；测试仅用临时目录；本地 `bin/mihomo` 为 gitignored 软链。
- 工作区收尾：清理测试产生的 ignored `runtime/` 与 `__pycache__/`；保留 gitignored
  `bin/mihomo` 软链供门禁复跑（不提交）。`runtime/` 无唯一内容（仅测试生成的
  `local.json`/`secret`/`.portpool-claims`/`.run-all-import.lock`）。
- PR：https://github.com/guicaiyue/mihomo-pool/pull/147（分支 `refactor/m2-1-store-foundation`；
  最终 head SHA 见 `git rev-parse HEAD` / worker_done 回执）。

## 9. 返工轮：独立检查 BLOCK 的逐条修复（2 BLOCKER + 3 MAJOR + MINOR）

- 触发：独立检查报告 `check-m2-1.md`（对 head `3b3a5db` 结论 **BLOCK**）与返工清单
  `rework-m2-1.md`；同一 PR #147/同一分支追加修复，不开新 PR、不改 base。
- 本轮 diff（`git diff --shortstat 3b3a5db HEAD`）：**19 files changed, 1605 insertions(+), 151 deletions(-)**
  （含新增 `mihomo_pool/adapters/store/lock.py`）；
  仍然**不接运行时**、不触 danger 区（证明见 §9.5）。
- 上一任返工 worker 留下的未提交改动按「保留有价值部分 + 修 bug + 补缺口」处理：保留其
  `store.assert_no_broken_db_evidence`、`backup.archive_broken_db_evidence`/`restore_database`
  重写、`manifest.detect_rollback` generation 校验、`paths.resolve_port_range`、`lock.py`、
  `legacy_export` 的 ports/meta/force 链、`atomic` 私有 tmp/符号链接拒绝、`source_meta` 隔离、
  secret 原始字节等方向；修掉其 `initialize_empty_state(allow_broken_evidence=…)` 漏参
  （真实 `TypeError` 隐患）、`startup_step` 未持锁导致并发双 `migrated`、脱敏只覆盖 payload 键、
  4 个新用例把 `make_full_fixture()` 的返回值当路径再包一层 `StatePaths()`（测试自身 bug）、
  以及一条把「合法 `name` 必须保留」写反成 `assertNotIn("name", …)` 的断言。

### 9.1 逐条修复

| 编号 | 缺陷（检查报告） | 修复 | 文件 | 红→绿负例 |
| --- | --- | --- | --- | --- |
| **BLOCKER 1** | 损坏/0 字节/半写/坏结构 DB 只当次 fail-closed，第二次启动静默重导旧 JSON 或空初始化 | `store.assert_no_broken_db_evidence(paths, allow=False)` 扫 `state.sqlite3.broken-*`、`-wal.broken-*`、`-shm.broken-*`，命中即 `StoreCorruptionError`（提示人工恢复）；`StateStore(..., allow_broken_evidence=False)` **构造即检查**（直接二次 `StateStore` 也拒绝）；`migrate_legacy_state`/`initialize_empty_state` 入口同样前置检查；`.broken` 证据不被覆盖、旧文件不动、不新建 DB。显式恢复入口：`restore_database` 成功后 `archive_broken_db_evidence` 把证据归档到 `runtime/legacy-state-backup/broken-db-<ts>/`（留证据、解除阻塞），人工重建走 `initialize_empty_state(allow_broken_evidence=True)` | `store.py`、`paths.py`（`broken_db_evidence`）、`legacy_import.py`、`backup.py` | `test_damaged_db_fail_closed_persists_across_restarts_with_legacy`、`..._without_legacy`、`test_damaged_db_variants_fail_closed_after_first_quarantine`（0 字节/垃圾/截断半写/坏 `schema_migrations` 结构）、`test_explicit_restore_recovers_from_quarantined_db` |
| **BLOCKER 2** | 迁移硬编码 `20000-20999`，生产 `22000-22999` 的 `country_bindings` 静默丢弃、无证据 | `paths.parse_port_range`/`resolve_port_range` 按既有优先级 **`configs/ports.conf` > `MPOOL_PORT_RANGE` > 默认 20000-20999** 解析（坏配置 `PortRangeConfigError` fail-closed）；整链显式注入：`startup_step(port_range=/env=)` → `migrate_legacy_state` → `import_legacy_into_store` → `normalize_settings(port_range, dropped=)` → `clean_country_bindings`；`StoreRepositories(store, port_range=)`、`SettingsRepository.replace_all/set_many/get_effective` 全部支持注入，未注入时按同一优先级解析；被丢弃的旧绑定进 `result["dropped_bindings"]` → `legacy_setting_binding_dropped` 警告事件 + import 摘要/decision 计数（不再静默） | `paths.py`、`normalize.py`、`legacy_import.py`、`repos_state.py`、`repositories.py`、`startup.py` | `test_config_ports_conf_production_range_preserves_bindings`（JP 22501 保留；US 23001/DE 20501 丢弃且有事件）、`test_env_and_config_port_range_priority_and_repository_roundtrip`（env 优先默认、conf 优先 env、repo 保存 22501、越界仍 `ValueError`） |
| **MAJOR 1** | pending/export 重试把 `local.json` 自定义三端口重置为 7893/17990/8443 | 迁移把 `legacy_ports` 持久化到 `meta.local_ports`；`export_legacy_state` 端口解析顺序 **显式 `ports` > `meta.local_ports` > 现有 `local.json` > 默认**，绝不用默认值静默覆盖已有值；每轮导出把解析结果写回 meta | `legacy_import.py`、`legacy_export.py` | `test_pending_retry_preserves_local_ports_after_export_failure`、`test_pending_retry_preserves_ports_after_manifest_failure`（且 manifest 与 local 内容 hash 一致）、`test_secret_trailing_newline_bytes_preserved_including_retry` |
| **MAJOR 2** | `restore_database` 恢复旧备份后 DB 与文件/manifest 静默分叉、`export_generation` 非单调、`force` 被忽略 | `detect_rollback` 新增 `db_generation != manifest_generation or outbox_max > db_generation` → `generation_mismatch`（fail-closed，需显式重导/恢复）；`restore_database` 校验（`quick_check` + `inspect_schema`）→ 计算 `new_gen = max(db_gen, db_pending, outbox_max, manifest_gen)+1` → 写 pending + outbox + `db_restored` 事件 → 原子替换（`-wal`/`-shm` 先挪开，失败回滚）→ 归档 `.broken` 证据；`export_legacy_state(force=True)` 真正实现（`mark_export_dirty(min_generation=max(manifest, pending))`）；`mark_export_dirty` 把 outbox max 与显式 floor 计入 | `backup.py`、`manifest.py`、`legacy_export.py`、`store.py` | `test_restore_old_backup_aligns_files_and_generation_monotonic`、`test_export_force_reexports_without_pending_monotonic` |
| **MAJOR 3** | 双进程同时启动：固定 `state.sqlite3.tmp`、无锁，互删/互移临时 DB | 新增 `lock.py`：`runtime/state.lock` **flock 独占**（同线程可重入、跨进程 poll 到 `timeout`（默认 30s）后 `StoreBusyError`，锁文件不删除以免 inode 竞争、0600）；`startup_step`（含迁移/首次导出/pending 重试）、`migrate_legacy_state`、`initialize_empty_state`、`recover_after_rollback` 全在锁内；临时 DB 改唯一名（`state.sqlite3.migrate-<pid>-<ns>`）且只清自己的文件；`_unique_backup_dir` 用 `os.mkdir` 原子创建；后到的进程拿到 `already_migrated` 后走「有 DB」分支返回 `normal`（幂等，不重复导出） | `lock.py`（新）、`startup.py`、`legacy_import.py`、`backup.py`、`errors.py`（`StoreBusyError`） | `test_concurrent_process_startup_is_safe`（fork 双进程 + barrier；断言无 err、恰好 1 个 `migrated` + 1 个 `normal`、generation=1、manifest 存在、无临时残留） |
| MINOR 1 | 合法 JSON 坏类型（sources `name:null`/`order:"0"`、ipq `node_ip` 异常）导致整次迁移校验失败 | `normalize_source_record`/`_normalize_source_optionals`：null 丢弃、非数字 `order/size/nodes` 丢弃、`doc_path` 规范化；`normalize_sources` 去重（`source_warnings` 记 `duplicate_id`）；`normalize_ipq`/`_clean_node_ip`：`ip` 统一 str、非数字 `ts` 丢弃并记 `ipq_warnings`；`list_sources` 补回 `doc_path`（导出不再丢旧字段） | `normalize.py`、`repos_state.py`、`legacy_import.py` | `test_malformed_valid_json_sources_ipq_normalize_and_doc_path` |
| MINOR 2 | `source_meta.json` 合法 JSON 但不可用时不隔离不导出，后续启动常驻 `report_extra` | `_read_source_meta`：非 dict/无可用时间 → `_bad_file`（`.broken` 证据 + `state_errors`），不再静默 None | `legacy_import.py` | `test_unusable_source_meta_quarantined_and_next_start_normal`（3 种负载下次启动 `normal`） |
| MINOR 3 | `secret` 尾随空白/换行导出字节被改写 | 值语义仍按 legacy `.strip()`，但**原始字节**存 `meta.secret_raw_b64`，导出优先写原始字节 → 逐字节一致；非 UTF-8 二进制仍按坏文件证据 + 生成新 secret（strict 模式 fail-closed） | `legacy_import.py`、`repos_state.py`、`legacy_export.py` | `test_secret_trailing_newline_bytes_preserved_including_retry`（33 字节往返 + manifest sha 一致） |
| MINOR 4 | 原子写临时文件先 0644 后 chmod；symlink/证据权限副作用 | `_open_private_tmp` 用 `os.open(O_CREAT|O_EXCL, mode)` 创建即 0600；`atomic_write_bytes`/`write_if_changed_bytes` 对符号链接直接 `StoreError`（不改外部目标 mode/mtime、不替换链接）；`quarantine_file` 证据 chmod 0600 | `atomic.py` | `test_atomic_temp_private_symlink_rejected_evidence_private` |
| MINOR 5 | 审计只脱敏 payload 键名，`reason`/`subject`/`actor` 与非 dict payload 不脱敏 | `redact.py` 新增 `sensitive_values`/`redact_text`/`redact_url_token`：按**已知敏感值**（secret、`ipq_ipapi_key`、`cf_base`、订阅 URL 及其 token）+ `token=/key=/secret=…`、`bearer …` 形态脱敏；`EventsRepository` 的 `actor`/`payload`、`DecisionsRepository` 的 `subject`/`reason`/`payload` 全部过一遍（非 dict payload 也处理） | `redact.py`、`repos_audit.py` | `test_audit_redacts_free_text_actor_reason_and_string_payload` |
| MINOR 6 | sources 非法 cron 不清 `next_run`；`doc_path` 导出丢失；重复 id 抛原始 `IntegrityError` | 非法/空 cron → `next_run=None`，合法 cron 保留快照值；`doc_path` 迁移写入并导出；重复 id 去重 + warning；`node_chains` 保持 M2-2 归属（schema v1 已含表，本 PR 只做基础迁移/导出） | `normalize.py`、`repos_state.py`、`legacy_import.py` | `test_invalid_cron_clears_next_run_valid_snapshot_kept`、`test_malformed_valid_json_sources_ipq_normalize_and_doc_path` |

**NIT 处理**

- `export_legacy_state(force=…)` 实现（不再"接受但忽略"）。
- `read_manifest`：只接受 `LEGACY_STATE_RELATIVE_PATHS` 内的相对路径（拒未知路径/manifest 自身/
  非 64 位 hex sha/非有限 `exported_at`）；`detect_rollback` 的 generation 一致性见 MAJOR 2。
- `backup_database` 用 `try/finally` 关闭 src/dst 连接（异常不泄漏）；`restore_database` 先挪
  `-wal`/`-shm` 再替换、失败回滚，避免旧 DB 失去 WAL。
- `initialize_empty_state` 的初始化事件与 `legacy_import_state=empty` 标记同一个事务（不再有
  「DB 存在但 marker 缺失」的中间态）。
- `_read_json_checked` 捕获 `RecursionError`（深嵌套坏 JSON 走证据而不是崩）。
- `startup_step` 的 pending 重试返回 `detection`（导出后立刻校验 manifest/DB 是否对齐）。
- 仍保留（有依据，不算缺陷）：`record_export_failure` 的记录动作本身用宽 `except`——失败记账
  不能掩盖原始 `ExportError`；`backup_database(now=…)` 参数保留未用（签名一致，未来记账用）；
  manifest 少列一个**存在**的文件时判 `report_extra` 诊断而非 fail-closed——旧文件合法缺失无法
  与「该有却没有」区分，数据不丢，只有 generation 不一致才 fail-closed。

### 9.2 红→绿（本轮现跑）

红（对阻塞 head `3b3a5db` 跑本轮新增负例，`git archive 3b3a5db` 到临时目录 + 拷入新测试）：

```text
$ python -m unittest tests.test_store_migration.CheckRegressionTests
Ran 17 tests in 0.093s
FAILED (failures=21, errors=1)
# 关键失败摘录
AssertionError: StoreCorruptionError not raised          # BLOCKER 1（6 处 subTest）
AssertionError: {'JP': 22501} != {'DE': 20501}           # BLOCKER 2（生产端口段被丢）
AssertionError: Tuples differ: (21001,21002,21003) != (7893,17990,8443)   # MAJOR 1
AssertionError: 'exported' != 'up_to_date'              # MAJOR 2（force 无效）
AssertionError: [('err',0,'OperationalError','table meta already exists')] is not false  # MAJOR 3
AssertionError: 'aaaa…' unexpectedly found in '{"events": …'   # MINOR 5（脱敏泄漏）
AssertionError: 123.0 is not None                       # MINOR 6（坏 cron 未清 next_run）
```

绿（本 worktree，修复后）：

```text
$ python -m unittest tests.test_store_migration       → Ran 40 tests in 0.345s / OK
$ python -m unittest tests.test_architecture          → Ran 17 tests in 0.330s / OK
$ python -W error::ResourceWarning -m unittest tests.test_store_migration tests.test_architecture
                                                      → Ran 57 tests in 0.699s / OK
```

### 9.3 门禁实测（本轮现跑，非旧数字）

| 命令 | 实测结果 |
| --- | --- |
| `.venv/bin/python tests/run_all.py` | `Ran 1032 tests in 82.554s` / `OK` / `mihomo-pool tests: 1032/1032 passed`（0 skip；上一轮 1015 + 本轮 17 条新负例）——**同步 master 前的数字，同步后见 §10.3（1047）** |
| `node tools/ui-audit.mjs` | `52 pass / 0 warn / 0 fail · 14 项检查域` / `ui-audit: OK` |
| `node tools/contrast-check.mjs` | `42/42 过 4.5:1` |
| `node tools/panel-nodes-smoke.mjs` | `OK`（节点/延迟/出口 IP/地理/状态 + testAll/runNodeTest/release/conflict） |
| 架构守卫 | 模块 ≤1000 行（最大 `repos_state.py` 600 行）、函数 ≤80 行、分层依赖方向、import 无副作用、`state.lock` 已入快照与 `STATE_MIGRATION_MATRIX` |

### 9.4 仓库外的独立复核脚本（不进仓库，直接打 public API）

除新增用例，本轮另在 `/tmp` 用独立脚本复核（不落在仓库内、不读真实 `runtime/`）：

```text
corrupt/zero|garbage, legacy=True|False: first=StoreCorruptionError second=StoreCorruptionError
    direct=StoreCorruptionError db_exists=False evidence_stable=True files_untouched=True
bad_schema / half_written: 两次均 StoreCorruptionError，DB 未被重建
-wal.broken-* / -shm.broken-* 单独存在: 两次均 StoreCorruptionError，直接 StateStore 也拒绝
unknown schema（缺 schema_migrations）: UnknownSchemaError ×2，DB 仍在且未被移走
explicit_restore: evidence_left=[] first=export_retried second=normal secret_bytes=True
ports.conf 22000-22999: bindings={'JP':22501,'FR':22000,'SG':22999} dropped_event=True（US 23001/DE 20501 丢弃有事件）
env 22000-22999: {'JP':22501}；默认段: {'JP':20501}（22501 丢弃）
repo range: saved={'JP':22501} out_of_range=ValueError
pending/export_fail|manifest_fail: action=export_retried ports=(21001,21002,21003) manifest_matches=True
restore: gen_before=2 db=1200 file=4321 detect=retry_export force=exported/4 manifest_gen=4 next_dirty=5 file_after=1200
concurrent×3: ['ok:migrated','ok:normal'] gen=1 manifest=True leftovers=[]
source_meta({"name":"x"}/[]/"hello"): errors=1 broken=1 next=normal
secret newline: bytes=33 exported_bytes_equal=True
atomic: tmp_modes=[0o600] symlink_errs=['StoreError','StoreError'] still_link=True victim_mode=0o644 evidence_mode=0o600
redact: leaks=[] redacted_marker=True
sources bad types: migrated=True count=1 doc_path=configs/sources/main.yaml warnings=[duplicate_id]
```

### 9.5 边界证明

`git diff --name-only 3b3a5db HEAD` 本轮只含 19 个文件：`docs/STATE_MIGRATION_MATRIX.md`、
`docs/plan/m2-1-store-foundation.md`（本计划 §9）、
`mihomo_pool/adapters/store/{atomic,backup,errors,legacy_export,legacy_import,lock(新),manifest,normalize,paths,redact,repos_audit,repos_state,repositories,startup,store}.py`、
`tests/fixtures/state_files_snapshot.json`、`tests/test_store_migration.py`、本计划文档。
未改 `server.py`/`mihomo_mgr.py`/`index.html`/`static/`/`tools/panel-*`/`deploy*`/`Dockerfile`/
`pipeline.conf`，未提交 `runtime/`、`configs/`、`.env`、`bin/mihomo`；测试只用临时目录。

### 9.6 未决 / 归属（本轮明确不做假实现）

- `source_meta` 缺失时回退 `source.yaml` mtime：**M2-3**（`PR_PLAN.md` 已列）；
- `node_chains` 域完整迁移/导出与 `schema` 演进：**M2-2**（v1 已含 `node_chains` 表，本 PR 只落表 + 基础导入导出）；
- `sqlite3`/WAL 生产基础镜像预检与 NAS bind mount 演练：**M2-6**；
- 运行时接入/默认后端切换/`/diagnose`/`/decisions`：**M2-2..M2-6、M3-3**；
- M2-2+ 调 `SettingsRepository`/`StoreRepositories` 时若既未显式传 `port_range`、`configs/ports.conf`
  也不可解析，则按默认段处理——生产入口（M2-6）必须显式注入；坏 `ports.conf`/`MPOOL_PORT_RANGE`
  抛 `PortRangeConfigError` fail-closed，不静默退回默认段；
- 停写/退场 `legacy_export`、清旧文件、删旧数据仍需另行审批（M5）。

## 10. 同步 master（M1-1 已合并）后的冲突调解与守卫对齐

返工提交推送后 PR #147 变成 `CONFLICTING`：master 已把 M1-1（composition root，`b594731`）合进来，
新增 `mihomo_pool/{__init__,domain,app,adapters/web,adapters/mihomo,adapters/probe,adapters/sources,runtime}`
与 `mihomo_pool/adapters/store/__init__.py` 的空骨架，并新增导入期静态守卫。按「不改 base、不 merge
master」的边界，这里**只把本分支 rebase 到最新 master**（`b594731`），冲突逐个手工解，然后重跑全部门禁。

### 10.1 冲突与解法（5 个文件）

| 文件 | 冲突性质 | 解法 |
| --- | --- | --- |
| `mihomo_pool/__init__.py` | 双方都是新增 | 取 master（M1-1 拥有包根 docstring），本 PR 不需要写它 |
| `mihomo_pool/adapters/__init__.py` | 双方都是新增 | 取 master |
| `mihomo_pool/adapters/store/__init__.py` | master 占位空骨架 vs 本 PR 真公开入口 | 取本 PR（M1-1 的占位就是留给 M2 填的，`docs/plan/m1-1-composition-root.md` 有说明，无测试断言它必须为空） |
| `tests/run_all.py` | 模块清单尾部 | 并集：保留 `test_composition_root`，追加 `test_store_migration` |
| `tests/test_architecture.py` | `ast.Import`/`ImportFrom` 相对导入判定 | 取 M1-1 的写法（`relative` 先算好、`elif relative:`）——它与本 PR 首轮修的是同一个 bug，M1-1 的形式更干净 |

### 10.2 M1-1 导入期静态守卫带来的三处调整（不是"修测试"，是代码合规）

M1-1 新增 `tests/import_guard.py`（`module_effect_violations`）并接入
`test_architecture.test_import_has_no_module_level_side_effects` 与
`test_composition_root.test_production_modules_have_no_module_level_globals_or_calls`：
模块/类体里**不许有可变容器、不许用非白名单装饰器、不许有 import 期调用**。

1. **三个上下文管理器改成类**：`@contextlib.contextmanager` 不在 `SAFE_DECORATORS` 白名单里，
   于是 `StateStore.transaction()` / `read_connection()` / `startup_lock()` 改成
   `_StoreTransaction` / `_ReadConnection` / `_StartupLock` 三个上下文对象（`store.py`、`lock.py`），
   行为逐条保留：外层 `BEGIN IMMEDIATE`、内层 `SAVEPOINT`、异常 `ROLLBACK [TO sp]`、
   写锁 `acquire/release` 与 `_tighten_files()` 时机、只读 `mode=ro` connection、锁重入/超时。
   **没有改守卫白名单**（不去动 M1-1 的 `tests/import_guard.py`）。
2. **不可变模块级常量**：`normalize.DEFAULT_SETTINGS` / `SOURCE_SCHEDULE_DEFAULTS` /
   `DEFAULT_LOCAL_PORTS`、`legacy_import.STATE_FILE_CONSEQUENCE`、`schema.MIGRATIONS`
   改成 `MappingProxyType({...})`（M1-1 的房规，`adapters/sources/fetch.py` 就是这写法）；
   `SettingsRepository.get_effective` 用 `_plain_defaults()` 还原成可变 dict 再 deepcopy；
   `lock._HELD` 改成不可变元组 `(thread_ident, lock_path)` + `global` 重绑定（可重入语义不变）。
3. **`tests/test_composition_root.py` 的探针模块数 21 → 37**：那个数字是「探针把
   `mihomo_pool/**` 全部 import 一遍」的计数，M2-1 新增 16 个 store 模块必然 +16；
   守卫意图（整包导入无副作用）不变，只更新计数并注明原因。

### 10.3 同步后的门禁实测（`b594731` + 3 个本分支提交）

| 命令 | 实测结果 |
| --- | --- |
| `.venv/bin/python tests/run_all.py` | `Ran 1047 tests in 84.329s` / `OK` / `mihomo-pool tests: 1047/1047 passed`（0 skip；含 M1-1 的 15 条） |
| `python -m unittest tests.test_store_migration` | `Ran 40 tests in 0.345s` / `OK` |
| `python -m unittest tests.test_architecture` | `Ran 18 tests in 0.574s` / `OK`（M1-1 的包骨架守卫 + 本 PR 的分层/规模/文件名守卫） |
| `python -m unittest tests.test_composition_root` | `Ran 14 tests in 1.596s` / `OK` |
| `node tools/ui-audit.mjs` / `contrast-check.mjs` / `panel-nodes-smoke.mjs` | `52 pass / 0 warn / 0 fail` / `42/42 过 4.5:1` / `OK` |

**独立复核事务/锁语义**（仓库外脚本，直接打 `StateStore`）；同时确认类化改写没有改变行为：

```text
rollback_k1=None            # 事务内插入后抛异常 -> 回滚
nested_k2=None              # 内层 savepoint 提交、外层回滚 -> 一起消失
commit_k3=v3                # 正常提交可见
readonly_write=refused: attempt to write a readonly database
reentrant=ok                # 同线程嵌套 startup_lock
cross_thread=busy           # 另一线程在持锁期间 timeout=0.3s -> StoreBusyError
after_release=acquired      # 释放后可再取
lock_mode=0o600
```

### 10.4 本 PR 现在的改动面（相对最新 master）

`git diff --name-only origin/master HEAD` 共 23 个文件：`docs/STATE_MIGRATION_MATRIX.md`、
`docs/plan/m2-1-store-foundation.md`、`mihomo_pool/adapters/store/*`（17 个模块 + `lock.py`）、
`tests/fixtures/state_files_snapshot.json`、`tests/run_all.py`（模块清单并集）、
`tests/test_composition_root.py`（探针模块数 21→37）、`tests/test_store_migration.py`。
`tests/test_architecture.py` 与 `mihomo_pool/{__init__,adapters/__init__}.py` 已与本 PR 无差异
（取 master / 同一处修复由 M1-1 收编）。未改 `server.py`/`mihomo_mgr.py`/前端/部署件/
`configs/`/`runtime/`/`bin/mihomo`。

## 11. 复检 BLOCK W1：真实损坏的 `-wal`/`-shm` 侧车

独立复检（head `fb41eec`）判定 **BLOCK**，唯一未过项是「坏 WAL/SHM DB 首次移 `.broken-*`
后跨重启 fail-closed」只在 `.broken-*` 证据文件和主库本身成立，**现存侧车文件没被检查**。

### 11.1 复检复现了什么（本机同一脚本，`fb41eec` 上红）

```text
garbage -wal                 action=normal     snap=None    evidence=0   # 已提交行静默丢失
flipped frame byte           action=normal     snap=None    evidence=0   # WAL 帧被改写也照丢
garbage -shm (valid wal)     action=normal     snap=1       evidence=0   # 不 fail-closed
orphan -wal (no db)          action=migrated   snap=1       evidence=0   # 侧车还在就迁到新库上
```

根因：SQLite 打开库时把「解析不了的 WAL」当成崩溃残迹直接忽略（`walIndexRecover`
遇到校验和不符就停），于是**已提交但未 checkpoint 的行静默消失**，也不报错。M2-1 的
既有 fail-closed 只覆盖「主库本身坏 / `.broken-*` 证据存在」。

### 11.2 新增 `adapters/store/sidecars.py`：打开前按文件格式校验侧车

只读、不改任何文件、不引依赖，按 <https://www.sqlite.org/fileformat2.html#walformat> 校验：

- **WAL 头**（32B）：magic ∈ `{0x377F0682, 0x377F0683}`、格式版本 `3007000`、
  页大小 512..65536 且为 2 的幂、**头校验和**（按 magic 末位决定大小端，滚动算法同
  `walChecksumBytes`）。
- **每一帧**（24B 头 + 页数据）：页号非 0、帧 salt 与 WAL 头一致、**跨帧累加校验和**
  与帧头记录值相等；帧区长度必须是 `24 + page_size` 的整数倍（否则是截断）。
- **`-shm`**（WAL 索引）：两份头副本（偏移 0 / 48）各自的 `iVersion==3007000`、
  页大小合法、`aCksum` 与前 40 字节校验和一致；**至少一份通过**即视为可用
  （SQLite 写入两份副本时可能只更新了其中一份）。全零/空文件视为「未初始化」放行
  （SQLite 会重建），小于 136 字节视为截断。
- 侧车是符号链接 → 直接判损坏（不跟随）。

判定语义（与验收口径逐条对应）：

| 场景 | 结果 |
| --- | --- |
| 主库 + 合法未 checkpoint 的 WAL/SHM（崩溃后） | **正常恢复**，已提交行保留，不误隔离 |
| 主库 + 合法 WAL 但 `-shm` 缺失 | 正常恢复（SQLite 会重建索引） |
| 主库 + `-wal`/`-shm` 垃圾、截断、头/帧校验坏、salt 不符 | **fail-closed**，主库与两个侧车一起移成 `.broken-<ts>` |
| 主库不存在但残留非空 `-wal`/`-shm` | **fail-closed**，侧车移成 `.broken-<ts>`，不当空库初始化 |
| 仅 `.broken-*` 证据存在 | 沿用既有逻辑持续 fail-closed |
| 显式 `allow_broken_evidence=True` / `restore_database` | 沿用既有语义（跳过预检 / 归档证据后恢复） |

**为什么严格**：残留半写帧理论上可被 SQLite 截断后忽略，但 M2-1 无法证明「哪些帧曾
durable 提交」，静默丢数据的代价高于要求人工确认；因此**帧校验和明确不符、帧区截断
都 fail-closed**，操作路径写在异常信息里（`restore_database`，或人工显式 allow）。
正常关闭时 SQLite 会 checkpoint 并删除侧车，所以「合法侧车」只有崩溃/异常退出才会出现，
这条严格线不影响日常路径。M2-6 的 SQLite/WAL 生产预检（镜像、NAS bind mount）仍是
另一层，不替代这里的 fail-closed。

挂点（都在打开前）：`StateStore.__init__`（直接构造也受保护）、`startup_step`、
`migrate_legacy_state`、`initialize_empty_state`；统一走 `store.guard_db_files`
（= 既有 `.broken` 证据检查 + 侧车检查 + 隔离）。`allow_broken_evidence=True` 时按既有
语义跳过。

### 11.3 复检点的其他收口（同一 PR）

| 项 | 处理 |
| --- | --- |
| `generation_mismatch` 无用例 | `test_generation_mismatch_is_fail_closed`：DB 侧 generation 超前 manifest → `generation_mismatch` + `requires_recovery` |
| pending 导出无 meta 回退 local.json 端口无用例 | `test_pending_retry_without_meta_falls_back_to_local_ports`：删掉 `meta.local_ports` 后重试导出仍保留 21001/21002/21003（不是默认 7893/17990/8443） |
| 启动锁超时无用例 | `test_startup_lock_timeout_raises_store_busy_error`：另一线程持锁时 `lock_timeout=0.2` → `StoreBusyError`，释放后正常 `initialized` |
| 空库初始化忽略坏端口配置 | `initialize_empty_state` 也 `resolve_port_range`（坏 `ports.conf`/坏 env → `PortRangeConfigError`，不建库） |
| `initialize_empty_state` 会把已有库 marker 改成 empty | 已有库 → 返回 `already_initialized` 并保留 marker；marker 为空/未知 → `StoreError` 拒绝覆盖 |
| `restore_database` 未持 startup 锁 | 纳入同一把 `runtime/state.lock`（`lock_timeout` 可调）；恢复期间别的进程不能同时启动/迁移 |
| 目录/DB symlink 会 chmod 到外部目标 | `StateStore` 拒绝符号链接的 `runtime/` 目录与 DB 文件；`ensure_private_dir` 拒绝 symlink；`_tighten_files` 跳过 symlink |
| `SENSITIVE_KEYS` 缺 `key`/`api_key` | 补 `key`/`api_key`/`apikey` |
| 恢复类错误未公开导出 | `__init__` 增导 `StoreBusyError`/`PortRangeConfigError`/`resolve_port_range`/`assert_no_broken_db_evidence`/`guard_db_files`/`assert_sidecars_healthy`/`sidecar_report` |
| 非 SQLite 备份抛 `sqlite3.DatabaseError` | `restore_database` 包成 `StoreError`（公开错误语义一致） |

### 11.4 测试与门禁

新增 `tests/test_store_sidecars.py`（17 条，已加入 `tests/run_all.py`）：

- 侧车：合法未 checkpoint WAL 恢复、合法 WAL 缺 `-shm` 恢复、垃圾 WAL、截断 WAL、
  帧校验和坏、垃圾 `-shm`、无主库只剩侧车（都验「两次启动 + 直接构造都 fail-closed、
  证据保留原字节、旧库不动、侧车不消失」）。
- 边界：`generation_mismatch`、pending 无 meta 回退、锁超时、`restore_database` 持锁、
  空库坏端口配置、空库不重标 marker、runtime 目录/DB symlink 不改外部 mode、审计脱敏
  `key`/`api_key`、公开导出、非 SQLite 备份错误类型。

| 命令 | 结果 |
| --- | --- |
| `tests/run_all.py` | `Ran 1064 tests in 84.156s` / `OK` / `1064/1064 passed`（0 skip；1047 + 17 新增；提交后复跑） |
| `tests.test_store_sidecars` | `Ran 17 tests` / `OK` |
| `tests.test_store_migration` / `test_architecture` / `test_composition_root` | 40 / 18 / 14 OK（探针模块数 37→38，新增 `sidecars.py`） |
| `node tools/ui-audit.mjs` | `52 pass / 0 warn / 0 fail` |
| `node tools/contrast-check.mjs` | `42/42` |
| `node tools/panel-nodes-smoke.mjs` | `OK` |

红 → 绿（同一探针脚本，仓库外、只用公开 API，见 §11.1 红侧）：

```text
garbage -wal                 action=StoreCorruptionError  evidence=3
garbage -shm (valid wal)     action=StoreCorruptionError  evidence=3
flipped frame byte           action=StoreCorruptionError  evidence=3
orphan -wal (no db)          action=StoreCorruptionError  evidence=2
```

## 12. 第二轮复检（W1 残留 / W2 / W3 / W4 + 变异矩阵）

第二轮独立复查（head `ba152d7`）判 **BLOCK**，剩余 2 BLOCKER + 2 MAJOR + 2 MINOR：
整帧边界截断/仅头/空 WAL 仍被当作合法 WAL 静默丢已提交行（W1）；主库 garbage + 有效侧车时
SHM 证据不是原字节（W2）；外部合法 WAL/SHM 无法识别却宣称已防（W3）；runtime 为 symlink 时
先归档外部文件再报错（W4）；侧车校验字段缺自动化变异覆盖 + 未知 marker 语义不一致（MINOR）。

### 12.1 红 → 绿（同一探针，旧 head `ba152d7` / 新 head）

```text
                                                 旧 head                         新 head
整帧边界截断（保留 SHM）                normal / snap=None / 0 证据   StoreCorruptionError / 3 证据
整帧边界截断（删 SHM）                  normal / snap=None / 0 证据   StoreCorruptionError / 2 证据
仅 WAL 头（保留 SHM）                   normal / snap=None / 0 证据   StoreCorruptionError / 3 证据
仅 WAL 头（删 SHM）                     normal / snap=None / 0 证据   StoreCorruptionError / 2 证据
空 WAL（保留 SHM）                      normal / snap=None / 0 证据   StoreCorruptionError / 3 证据
空 WAL（删 SHM）                        normal / snap=None / 0 证据   StoreCorruptionError / 2 证据
主库 garbage + 有效侧车                 WAL 原字节=True / SHM=False    WAL=True / SHM=True（原字节）
runtime symlink + 外部坏侧车            外主库仍在=False（被移走）       StoreError / 外部主库仍在=True
```

### 12.2 W1：严格 WAL/SHM 口径（`sidecars.py`）

存在 `-wal` 即必须整体自洽，否则 fail-closed：

- 大小 `32 + N*(24+page_size)`（`N >= 1`）、magic/版本 `3007000`/页大小 2 的幂、头校验和 OK；
- 逐帧：页号非 0、帧 salt 与 WAL 头一致、跨帧累加校验和与帧头记录值相等；
- **至少 1 个已提交帧**（`db_size > 0`），**最后一帧必须是提交帧**（拒绝尾随未提交帧）；
- 拒绝 0 字节 WAL、仅 32 字节头、帧区尾部半帧（非整数倍）；
- `-shm` 有可用索引头时与 WAL 交叉校验：`szPage`、`aSalt`、`mxFrame`（= 帧数）、`nPage`、
  `aFrameCksum`（末帧累加校验和）全部一致；索引头存在但 WAL 缺失/0 字节/仅头 → fail-closed；
  全零/缺失索引允许（SQLite 会重建），**但 WAL 仍须通过上面全部严格规则**；
- WAL 页大小与主库页大小必须一致。

取舍（与其他口径一致）：SQLite 对解析不了的 WAL 会当崩溃残迹整份忽略——已提交未 checkpoint
的行静默消失。M2-1 无法证明「哪些帧曾 durable 提交」，所以**宁可要求人工确认**（`restore_database`
或用备份 + 显式 `allow_broken_evidence=True` 重建）；正常关闭时 SQLite checkpoint 并删除侧车，
日常路径不受影响。M2-6 的 SQLite/WAL 生产预检仍是另一层。

### 12.3 W2：打开 SQLite 之前预检 + 侧车快照（归档保持原字节）

根因：主库 garbage 时 `_open_existing` 仍 `sqlite3.connect`，SQLite 失败前已改写 `-shm`
（`iChange` 等）——归档到的 SHM 不是操作前字节。

现在 `guard_db_files` 在任何连接之前完成全部只读预检（`sidecars.sidecar_report`）：

1. 符号链接检查（W4，见 §12.4）；
2. `.broken-*` 证据存在 → fail-closed（沿用）；
3. **主库文件头**：`SQLite format 3\0`、页大小 2 的幂 512..65536、文件大小是页大小整数倍且
   ≥ 512 字节；0 字节/垃圾/半写（非整数倍）主库**直接判损坏，不交给 SQLite**；
4. WAL 严格校验 + `-shm` 交叉校验 + 与主库页大小一致性 + 缺主库残留侧车。

判坏时**不打开 SQLite**，主库 + `-wal` + `-shm` 原样 `os.replace` 成 `.broken-<ts>`（三件字节与
操作前完全一致，证据不覆盖，原路径不留残留）。

打开前另对侧车做内存快照（`sidecars.snapshot_sidecars`）：`_open_existing` 若仍因 SQLite 报错
（例：主库头合法但 page-1 b-tree 类型被改 → 打开后才 malformed）而隔离，侧车证据用**快照原字节**
`atomic.write_evidence_bytes` 落盘（即使 SQLite 已改写或删除侧车文件）。
文档已说明：该后置失败路径里 SQLite 可能已把 WAL 重放进主库，主库证据是「已恢复后的库」
（数据不丢），侧车恒为打开前原字节；前置失败路径三者均为原字节。

### 12.4 W4：`StateStore.__init__` 先查 symlink 再 guard

`guard_db_files` 第一行改为 `assert_no_symlinked_state(paths)`（runtime 目录 / `state.sqlite3`
/ `-wal` / `-shm` 任一为符号链接即 `StoreError`），在任何证据/侧车检查与归档之前；`allow=True`
也不跳过 symlink 检查。`-wal`/`-shm` 为符号链接由 `sidecars.inspect_*` 判 corrupt（拒绝跟随、
不动外部目标）。测试断言外部文件原字节/位置不变、外部目录无 `.broken-*`。

### 12.5 W3：明确声明「不识别外部合法 WAL/SHM」

WAL/SHM 格式**没有数据库身份字段**。`sidecars.py` docstring 已删除任何「区分不属于本库的侧车」
式承诺，改为明确声明已知局限：本模块只证明「WAL/SHM 自身结构自洽且与主库页大小、索引头一致」，
**无法识别从另一个同 schema 库复制过来的合法 WAL/SHM**（那种文件内部校验全过，SQLite 会当成
自己的日志重放，从而覆盖目标库内容）。可靠归属校验需要库级 identity（DB 内 UUID + 外部凭据
比对），属后续 RFC 范围，本 PR 不实现也不宣称已防。

### 12.6 MINOR：未知 marker 与 `allow` 语义

- `initialize_empty_state`：只有已知 marker（`empty`/`done`）返回 `already_initialized` 且不改写；
  其余（空/未知，如 `weird`）一律 `StoreError`，不覆盖。与 §11.3 口径一致，补了用例。
- `allow_broken_evidence=True`（人工显式放行）：跳过证据与侧车检查；若残留的是**合法 orphan WAL**
  （主库缺失），会按无旧状态建空库，orphan 里的数据不会自动并入——这是放行语义，需先备份/恢复，
  已在 `guard_db_files` docstring 写明，不扩大行为面。

### 12.7 测试与变异矩阵

`tests/test_store_sidecars.py` 17 → 52 条（新增 35 条：整帧边界截断/仅头/空 WAL 各含保留与
删除 SHM、尾随未提交帧、帧区尾部半帧、WAL/主库页大小不一致、SHM `mxFrame`/`salt`/`nPage`/
`aFrameCksum` 不一致、仅 SHM 无 WAL、全零 SHM 允许并恢复、4 帧合法 WAL 恢复绿例；
W2 主库 garbage×2 / 半写 / page-1 malformed 的归档原字节；W4 symlink 外部文件不变；
marker 未知→`StoreError`、已知→`already_initialized`；`TestSidecarFieldMutations` 逐字段变异）。

逐分支变异实测（在实现里逐个去掉检查后跑 `tests.test_store_sidecars`，本机实跑）：

| 去掉的检查 | 结果 |
| --- | --- |
| WAL 头校验和 / 帧 salt / 页号 0 / 仅头 `frames<1` / 无提交帧 / 尾随未提交帧 / 帧区整数倍 | 全 RED |
| SHM `<136` / 头校验和 / 全零 / version / 页大小 | 全 RED |
| 交叉校验 `mxFrame` / `nPage` / `salt` / `aFrameCksum` / WAL-主库页大小 | 全 RED |
| 主库 magic / 页对齐 / 缺主库残留侧车 / guard 跳过侧车预检 / 不做 symlink 检查 / 不留侧车快照 | 全 RED |
| 主库 ≥512B 下限 | 存活：与「页对齐 + magic」等价冗余（size<512 且 512..65536 的合法页大小不可能对齐），保留作显式防御 |

### 12.8 门禁

| 命令 | 结果 |
| --- | --- |
| `tests/run_all.py` | `Ran 1099 tests in 83.902s` / `OK` / `1099/1099 passed`（0 skip；1064 + 35 新增） |
| `tests.test_store_sidecars` | 52 OK |
| `node tools/ui-audit.mjs` / `contrast-check.mjs` / `panel-nodes-smoke.mjs` | 52 pass / 0 warn / 0 fail · 42/42 · OK |
| 模块数 | 不变（38，无新模块；`test_composition_root` 无需改） |
