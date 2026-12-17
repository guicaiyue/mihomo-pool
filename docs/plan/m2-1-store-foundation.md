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
