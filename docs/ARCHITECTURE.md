# mihomo-pool 目标架构与契约索引（RFC v2.1）

> 本文是 **RFC v2.1（2026-12-16）M0-1 文档与契约基线**的架构总览，基线为 `master` `28b9c07`。
> 本轮只固化目标与现状边界，**不改运行代码、不改行为/默认值、不碰生产**。
> 与 [`docs/v2-redesign.md`](v2-redesign.md) 的区别：那份是 2026-12-11 已落地的「来源/节点/端口」
> 重构历史设计；本文及配套 ADR 描述下一阶段智能化重构（SQLite 状态权威、Command/Effect、
> 控制面智能、前端 ESM）的目标契约。
> 基线数字一律来自当前 checkout 的 [`tools/baseline_stats.py`](../tools/baseline_stats.py) 输出，
> 不抄记忆里的旧数字。

## 0. 文档索引

| 文档 | 用途 |
| --- | --- |
| [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) | 本文：分层、依赖、权威边界、Command/Effect、并发与进程态 |
| [`docs/adr/0001-state-authority.md`](adr/0001-state-authority.md) | 状态权威与内容文件例外（方案 A） |
| [`docs/adr/0002-module-boundaries.md`](adr/0002-module-boundaries.md) | 模块边界、组合根、import 无副作用 |
| [`docs/adr/0003-command-effect-sqlite.md`](adr/0003-command-effect-sqlite.md) | Command/Effect、SQLite WAL、失败补偿 |
| [`docs/adr/0004-migration-rollback.md`](adr/0004-migration-rollback.md) | 迁移/回滚协议与导出 manifest 崩溃一致性 |
| [`docs/adr/0005-control-plane.md`](adr/0005-control-plane.md) | 控制面智能默认值、诊断与脱敏 |
| [`docs/adr/0006-frontend-esm.md`](adr/0006-frontend-esm.md) | 前端原生 ES modules（无构建） |
| [`docs/STATE_MIGRATION_MATRIX.md`](STATE_MIGRATION_MATRIX.md) | 文件/来源 → 现状语义 → 权威归属 → 目标存储/导出 → 约束/测试 |
| [`docs/API_CONTRACT.md`](API_CONTRACT.md) | 35 路径 / 36 method+path、鉴权、冻结字段与契约变更审批 |
| [`docs/APPROVAL_MATRIX.md`](APPROVAL_MATRIX.md) | 主人需拍板的 10 项节点与 `pipeline.conf` danger 对照 |
| [`docs/INTELLIGENCE_DEFAULTS.md`](INTELLIGENCE_DEFAULTS.md) | 控制面能力开关、参数默认值、诊断码、保留期、opt-in |
| [`docs/TEST_PLAN.md`](TEST_PLAN.md) | 827 例逐文件映射、五层测试划分、新增测试与门禁目标 |
| [`docs/PR_PLAN.md`](PR_PLAN.md) | 17 个 PR 的范围、验收、风险与负责环节（RFC 正文 16 为笔误，按 §8 表 17 项为准） |
| [`docs/plan/m0-1-docs-contract-baseline.md`](plan/m0-1-docs-contract-baseline.md) | M0-1 本轮计划、基线与加载记录 |
| [`docs/plan/m0-2-contract-guards.md`](plan/m0-2-contract-guards.md) | M0-2 契约快照/架构护栏计划、反向验证与加载记录 |
| [`docs/plan/m0-2-fix-flake-scope.md`](plan/m0-2-fix-flake-scope.md) | M0-2 补丁：测试抖动修复与 17 PR/授权 gate 文档口径同步计划 |

## 1. 目标分层与依赖方向

### 1.1 目标目录

```text
mihomo_pool/
  domain/                 # 纯逻辑：无文件/网络/线程/环境/直接时钟（时钟注入）
  app/                    # 命令/查询/调度/诊断/组合（应用服务）
  adapters/
    store/                # SQLite、迁移、legacy 导出、备份恢复
    mihomo/               # 内核进程与控制口 IO
    sources/              # 来源拉取/转换/内容文件读写
    probe/                # 公网 IP、出口测速、链式探测、监听口握手
    web/                  # 薄 HTTP 路由与静态资源（handler factory）
  runtime/                # 唯一装配入口：create_app / make_server / 生命周期
```

依赖方向：

```text
web ─┐
     ├─> app ─> domain
adapters ──> app 定义的接口 / domain
runtime ──> 以上全部（组合根）
domain ──> 仅 stdlib + 纯逻辑（不得反向依赖 app/adapters/runtime/web）
```

- `domain`：纯函数/纯领域对象。**零 I/O、零网络、零线程、零 `os.environ`、零直接
  `time.time()`/`datetime.now()`**；需要时间、ID、随机数一律注入。
- `app`：命令（Command）与查询（Query）、调度、诊断、决策/事件编排、跨表事务边界、
  失败补偿。通过适配器接口做 I/O，不直接 `open`/`sqlite3.connect`/起线程。
- `adapters`：具体 IO 实现（SQLite store、mihomo 控制口/进程、来源文件与 HTTP、探测、
  HTTP 静态资源）。可被替换为假实现用于测试。
- `runtime`：唯一装配入口，显式构造依赖（DB、适配器、app、clock、config），不依赖模块级单例。
- `web`：薄路由层，只做鉴权/参数解析/调用 app/序列化响应；路由表可由 handler factory 注入 app，
  不把业务逻辑搬回路由。

### 1.2 组合根与入口

M1-1 已落地的组合根（`mihomo_pool/runtime/app.py`、`mihomo_pool/runtime/server.py`）提供：

- `create_app(config)`：显式读取/接收配置（环境、根目录、端口范围、内核/控制口地址、
  history 上限等），构造 store、适配器、app、调度器；**不做模块级 I/O**。
- handler factory（如 `make_handler(app, config)`）：生成 HTTP Handler，去掉对模块级
  `POOL` 的依赖，测试可注入 Fake/临时目录。
- `make_server(app, config)`：构造 HTTP server 与生命周期钩子（启动/关停后台任务）。
- `server.py` 保持**薄入口**：只解析薄配置、调用 `create_app`/`make_server`、启动服务；
  `python3 server.py` 启动命令不变，`start.sh`/`Dockerfile` 不改。

`server.py` 现有非 HTTP 逻辑的归属（M1-1 起迁移，本轮只记录归属）：

| 现有符号/逻辑 | 目标归属 |
| --- | --- |
| `public_ip` / `public_ip_info` / `PUBLIC_IP_CACHE` / `PUBLIC_IP_SOURCES` | `adapters/probe` 或 `app` 服务（网络 + 缓存） |
| `origin_url` / `local_view` / `auth_state` / `announce_host` | 纯逻辑/配置：`domain` 或 `app` 查询（鉴权结论唯一出处 `auth_state`） |
| `panel_version` / `PANEL_VERSION`（image / git / mtime 三来源） | `runtime` 或 `adapters`（环境/git/文件 mtime） |
| `_convert_or_explain` / `_convert_hint` / `_scrub` / `_converter_is_local` / `_open_converter` | `adapters/sources` 或 `app` 导入服务 |
| `save_local_node_file`（写 `configs/local-node.yaml`） | `runtime` 的导出生效（Effect） |
| `load_env` / `ENV` / `HOST` / `PORT` / `TOKEN` / `CONTROLLER` / `BIN` / `SUBCONVERTER` | `runtime` 配置加载（显式传入 `create_app`） |
| `Handler._authed` / `_static` / 路由分支 | `adapters/web` 薄路由；鉴权边界与静态路径防穿越契约不变 |
| `main()` 里启动的 `startup`、`save_local_node_file` 线程 | `runtime` 生命周期显式启动、可关停（不随 import 启动） |

### 1.3 禁止模块级 I/O、单例、后台线程与 import 副作用

目标规则（M1-1 及之后的架构守卫）：

- **import 任意模块不得**：建目录、读写文件、建数据库连接、联网、起线程/进程、读取 `.env`
  或改写环境、执行 `git`/`subprocess`、注册全局后台任务。
- 禁止模块级单例（如模块级 `POOL = Pool(...)`）；调用方通过 `create_app`/参数注入。
- 后台线程只能由 `runtime` 显式启动并可停止（`stop_autotest`/关停钩子）。
- 模块级常量必须是纯字面量/纯函数派生（如 `DEFAULT_SETTINGS`、`COUNTRY_CENTROID`）。

M1-1 已消除 `server.py` import 期副作用并把 handler/生命周期移入包；下列旧基线记录保留作
迁移对照（`Pool.__init__` 的隐式写盘仍按计划留到 M2 Store 迁移，由「import 不构造 Pool」和
测试显式注入/临时根守卫隔离真实 `runtime/`）：

| 位置 | 现状 | 影响 / 目标 |
| --- | --- | --- |
| `server.py` import 期（**M1-1 已消除**） | `load_env()` 读 `.env`/环境；`PANEL_VERSION = panel_version()` 调 `git`；`POOL = Pool(...)` 建 `runtime/`/`configs/` 并读写 `local.json` 等；`PUBLIC_IP_CACHE` 模块态 | M1-1 改为显式 `Config`/`create_app`/`make_handler`/`make_server`，`server.py` 仅薄入口；`tests/run_all.py` import flock 已删除，测试用显式 app/config + 临时根 |
| `mihomo_mgr.py` `Pool.__init__` | 建目录、读/写多个状态文件、启动时可能生成 `secret`/`local` | 目标：`create_app(config)` 显式构造 + 迁移/启动决策在 runtime 完成；构造不再隐式写盘 |
| `server.py main()`（**M1-1 已迁移**） | 起 `startup`、`save_local_node_file` 守护线程 | 已移入 `runtime/server.py::Lifecycle`，仅由 `start_background()`/`run()` 显式启动、`stop_background()`/`shutdown()` 关停并可注入测试 |
| `mihomo_mgr.py` 时间/IO | 领域逻辑与 `time.time()`、文件系统、controller 混杂在一个 7042 行模块 | 目标：M1-2 抽纯领域，M2 拆 store/adapters，M5 收口旧实现 |

### 1.4 规模预算与例外登记

基线（`28b9c07`，`tools/baseline_stats.py`）：

| 指标 | 当前值 |
| --- | --- |
| `mihomo_mgr.py` 行数 | 7042 |
| `Pool` 方法数 | 214 |
| 模块级函数数 | 26 |
| ≥100 行 `Pool` 方法数 | 8（`__init__`、`repair_port_entry`、`probe_chain`、`_check_ip_quality`、`rebuild_source`、`_phase2_doc`、`port_entries_view`、`reload`） |
| `server.py` 行数 | 1047 |
| `server.py` 唯一 `/api/v1` 路径 / method+path | 35 / 36（13 GET + 23 POST，PR-D item 209 有意新增 `/api/v1/sources/cron`；PR-C 已新增 `/api/v1/nodes/chain`） |
| `index.html` 行数 / `<script>` / 内联 `on*=` | 3472 / 4 / 57 |
| 测试总数 | 827（RFC §7 基线；M0-1 830；M0-2 854；PR-A 854；PR-B 866；PR-C 883；PR-D 新增订阅 cron/调度/diff 24 条后 907，退回修复补 5 条后 912；item 210/206 追加修复后 926；item 215 治理守卫后 938（当轮实测）；`tests/run_all.py` 加载 14 个模块） |

目标预算（新增/重构代码执行；旧 `mihomo_mgr.py` 作为遗留基线由 M1/M2/M5 拆分）：

- 单个 Python/JS 模块 **≤ 1000 行**。
- 新增函数/方法 **≤ 80 行**（按源码行数）。
- 禁止新增模块级 I/O、单例、后台线程；架构测试检查依赖方向、import 副作用、`domain` 无 IO、
  模块规模与函数规模、单入口、旧代码删除后保留删除守卫。

例外登记表（初始为空；需要例外时在 PR 中登记，写明文件、原因、退出计划）：

| 文件/符号 | 当前行数或超限项 | 理由 | 退出计划 |
| --- | --- | --- | --- |
| （暂无新增例外） | — | — | — |

## 2. 权威边界（方案 A）

详细逐文件表见 [`docs/STATE_MIGRATION_MATRIX.md`](STATE_MIGRATION_MATRIX.md) 与
[ADR 0001](adr/0001-state-authority.md)。这里只给总则：

- **SQLite（目标 `runtime/state.sqlite3`）拥有可变控制状态、索引、元数据、审计/决策记录、
  节点健康画像**：settings、port_entries、node_overrides/disabled_nodes、last_delays/probe_samples、
  ipq 三缓存、local_identity/cf_base、secrets、sources 索引、merged_source/source_meta、events、
  decisions、entry_policy_state、schema/meta 等。
- **内容/只读输入权威文件（保留为文件，不迁 DB blob）**：
  - `configs/sources/*.yaml`：导入/上传的订阅原文（离线重启/回滚用；DB 只存索引/元数据/指纹/节点目录）；
  - `configs/history/*` 与 `configs/history/.prune-state.json`：历史留档与清理记录；**`.prune-state.json`
    与历史文件同目录保留文件为唯一权威**，DB 不双写（可选只记索引，须证明旧镜像回读语义）；
  - `configs/ports.conf`：只读输入，优先级 **文件 > `MPOOL_PORT_RANGE` > 默认 `20000-20999`**；
    生产 NAS 为 `22000-22999`，不迁 DB、不改优先级。
- **原子派生产物**（由 app/effect 以 tmp+fsync+replace 生成；失败不得污染上一份）：
  - `configs/source.yaml`（合并结果，`reload()` 唯一读取入口）；
  - `runtime/config.yaml`（mihomo 运行配置）；
  - `configs/local-node.yaml`（本机节点订阅；仓库当前**没有** `runtime/local-node.yaml`，M2 不新增副本）。
- **遗留与运行期非面板状态**：
  - `runtime/port_assignments.json`（代码已无引用的遗留文件）：不迁移、保留不动、文档标注；
    删除需单独审批；
  - `runtime/cache.db`（mihomo BoltDB，新库命名 `state.sqlite3` 避开）、geo 库、`sing-box-config.json`、
    `*.log`：留在 `runtime`，不迁 DB；
  - 旧并发/损坏痕迹（`.portpool-claims/`、`.run-all-import.lock`、`*.tmp`、`*.broken-*`）：过渡/证据保留原则不变。

方案 A 明确**不采用**「来源原文/历史入 DB blob（方案 B）」；若改 B 需主人批准（见
[`docs/APPROVAL_MATRIX.md`](APPROVAL_MATRIX.md) 第 9 项）。

## 3. Command / Effect 与 SQLite 事务模型

详见 [ADR 0003](adr/0003-command-effect-sqlite.md)。总则：

### 3.1 Command（命令）

- 唯一状态变更入口；单事务短事务（`BEGIN IMMEDIATE`），只做校验、改 DB、追加
  `events`/`decisions`、写 outbox/export dirty，提交后返回同步回执。
- 事务内**禁止**：网络、subprocess、长文件读写、`sleep`、controller 调用、探测/测速。
- 进程级写锁 + 单写 connection 串行；读路径每请求/线程独立只读连接：
  - WAL 模式、`busy_timeout`、`foreign_keys=ON`；
  - 不跨请求持有长读事务；不把单连接 `check_same_thread=False` 共享给多线程；
  - DB/WAL/SHM 权限 `0600`；
  - 明确 checkpoint 策略（默认自动 checkpoint + 受控长读/关停前截断；在 M2-1 测试钉住）；
  - **单容器假设**：多进程同开同一 DB 禁止/需文件锁（由部署边界保证，文档显式声明）。

### 3.2 Effect / Job（效果）

由 effect runner/job 执行，可被 scheduler/reconcile 复用：

- 原子写派生产物：`configs/source.yaml`、`runtime/config.yaml`、`configs/local-node.yaml`；
- `POST /configs` reload（controller）；`ensure_running`；listener 重建；
- 来源拉取/转换；全量测速；IPQ 出口探测；链式探测；历史清理/加载；导出（legacy JSON/outbox）；
- reconcile 动作与自动测速轮次。

HTTP 可同步等待 job 完成以保持既有同步 API 回执，但**不持状态写锁等待**；job 结果通过命令落库。
目标修正的现有长锁问题：`reload()` 持锁包含 `ensure_running`（最长 ~20s）/`ctrl.load_config`/节点
构建；`refresh_delays` 外层锁内调 `check_ip_quality`；`probe_chain` 全程持锁做 controller 网络 I/O。

### 3.3 失败补偿与兼容字段

- 保留 `save_port_entry` 的「apply 失败恢复旧 entries 再保存」与 `sync_country_zones` 的失败恢复；
- 提交前预校验 + 提交后补偿/最终提交；保持回执键 `applied/saved/write/skipped`；
- 跨表（`settings.country_bindings` + 自动条目 `auto_country`）同事务或补偿用例；
- 写穿由唯一 `legacy_export.py` 负责：DB 提交后导出 old JSON（含非 JSON `secret`），导出失败保留
  dirty/outbox，在 `state_write`/回执中可见并后台重试；禁止「DB 已改、旧 JSON 未改」静默存在；
- 兼容字段与语义逐条保留：
  - `state_write_failures`、`state_write_last`、`status.state_write/state_errors/state_history`；
  - 读坏文件挪 `*.broken-<ts>` 留证据并报 `state_errors/state_history` 等价信息；未知 schema/解码/
    迁移校验失败 fail-closed，不以空状态覆盖旧数据；
  - 历史写失败不使导入失败（`written:false`/`write_error`/`reason`）；`last_delays` 保存失败不抛（记录）；
  - 测试覆盖 DB 提交失败、导出失败、WAL/磁盘满、只读卷、并发写。

### 3.4 进程态 vs 持久态

| 类别 | 成员 | 说明 |
| --- | --- | --- |
| 进程态（不迁 DB） | `core_health`、`auto_health`、`ipq_health`、`log_health`、`started_ts`、`_last_probes`（`PROBE_STATE_TTL_S=600`）、`panel_version` 缓存、`runtime_ok`/`last_error`、`_source_refresh_inflight` 单飞表 | 重启后语义与“新进程”一致；面板显式标注“本进程” |
| 持久态（迁 DB） | settings、port_entries、disabled_nodes、last_delays/probe_samples、ipq 三缓存、local 身份/cf_base、secret、sources 索引（含 item 209 `cron/next_run/last_attempt/last_run/last_status/last_error/last_diff`）、source_meta/merged_source、历史索引（如做）、events/decisions/node_health/entry_policy_state | 唯一可变权威在 SQLite；`.prune-state.json` 例外保留文件唯一权威 |
| 文件权威/只读输入 | `configs/sources/*.yaml`、`configs/history/*`、`configs/history/.prune-state.json`、`configs/ports.conf` | 内容/输入权威；DB 不替代、不静默重建 |
| 派生产物 | `configs/source.yaml`、`runtime/config.yaml`、`configs/local-node.yaml` | 可由 DB/内容文件原子重建 |

`node_health.state` 必须区分：`unknown`/无样本、`"x"`（测过无值）、IPQ 关闭/无数据、样本陈旧；
不默认成 healthy/dead。重启语义变化需在测试/文档中显式。

### 3.5 调度、看护常量与 single-flight

保留现有常量/语义（实现时全部可注入时钟/配置）：

| 项 | 值/语义 |
| --- | --- |
| 自动循环等待 | `_auto_loop` 每 `1s` 唤醒（`_auto_stop.wait(1.0)`），先看护再看护/测速 |
| 内核看护频率 | `SUPERVISE_INTERVAL_S = 5` 秒 |
| 内核重启退避 | `10s .. 300s` 指数退避（`SUPERVISE_RETRY_MIN_S/MAX_S`） |
| 核心日志检查 | `CORE_LOG_CHECK_S = 60` 秒（只 `stat`；超 `CORE_LOG_MAX_BYTES=8MiB` 轮转，保留尾部 1MiB 到 `.1`） |
| 自动测速周期 | `settings.auto_test_s` 秒；失败退避 `AUTO_RETRY_MIN_S=30` .. `AUTO_RETRY_MAX_S=300` |
| 订阅 cron 调度 | `_cron_loop` 每 `1s` 唤醒调 `scheduler_tick()`（`scheduler_tick(now=...)` 可注入假时钟同步测试）；5 段本地时区 cron，`next_run` 严格晚于当前时刻；重启重算并跳过停机期间错过的窗口；早于下一窗口不补跑；失败也推进 `next_run` |
| 来源刷新 single-flight | `refresh_url_sources()` 按来源 id 共享 in-flight 结果；同一来源并发拉取只跑一次；每批成功来源只做一次 `rebuild_source()` + 一次 `reload()`；失败不写来源文件/不重建合并；拉取与分析网络在锁外，不阻塞其它面板请求 |
| 探测状态 TTL | `PROBE_STATE_TTL_S = 600` 秒（重启清空） |
| 监听口握手 | `LISTEN_PROBE_BUDGET_S=2.0`（`listeners` 预算夹 0.5–10s）；`LISTEN_SETTLE_S=0.2` ×最多 3 次 |
| IPQ | `IPQ_TTL=48h`、`NODE_IP_TTL=6h`、`IPQ_BUDGET_S=45`、`IPQ_MAX_IPS=40` |
| 历史上限 | 默认 50 份 / 不限字节（`MPOOL_HISTORY_MAX_FILES/BYTES` 可调） |

single-flight 要求：reconcile 与 HTTP reload 单飞，避免同时重启/加载内核；自动测速轮次/风暴/
退避需假时钟测试（M2-5）。调度与看护不得在 import 期启动线程。

## 4. 测试与守卫（摘要）

分层、827 例映射与新增测试见 [`docs/TEST_PLAN.md`](TEST_PLAN.md)。M0-2 已落地的守卫：

- 契约快照：`tests/test_contract.py` + `tests/fixtures/api_contract_snapshot.json` 冻结 35 路径 /
  36 method+path 关键成功字段形状、关键失败码（400/409/500/401/404）、鉴权/公开边界与静态路径；
  旧字段只增不改（快照缺失/改型红，新增字段通过）；
- 路由清单守卫：`tests/test_architecture.py` 解析 `server.py` + `mihomo_pool/**/*.py` 的 handler 路由，核对 35/36/13/23 并与契约快照
  和 `docs/API_CONTRACT.md` §3 逐项对照；
- 状态文件清单守卫：`tests/fixtures/state_files_snapshot.json` 冻结代码文件名常量、
  `docs/STATE_MIGRATION_MATRIX.md` 必含名字与 `sources_json_schedule_fields`（item 209）；不依赖真实 `runtime/` 文件；
- `pipeline.conf` gate 三条命令未放宽、`tests/run_all.py` 仍把 SKIP 当失败（只读断言）；
- 项目 skill 契约守卫：`tests/test_skill_contract.py` 断言 `mihomopool-{dev,check,release}` 的必填章节/关键词（影响面清单、负例测试、不变量/反例实验、四类边界、已加载、隔离前置、worker 重试/接管），helper 负例自测保证缺项会真红；
- 四类边界行为回归：历史恢复同步与回滚、`ipq_enabled=0` 纯度账本、多来源 `diff.analysis` 按来源归属与视图、cron 永不匹配表达式拒绝且不落盘（`tests/test_mgr.py`/`tests/test_api.py`）；
- `mihomo_pool/` 包骨架（M1-1 已落地）：强制模块 ≤1000 行、新函数 ≤80 行（例外登记）、
  `domain` 无 I/O/环境/直接时钟、依赖方向、import 无模块级副作用；旧大文件只记基线快照，
  不冻结成永久上限。M1-1 退回修复后静态守卫覆盖函数 decorator/default args/annotation、
  class bases/metaclass、模块/类级可变容器；动态守卫在整棵临时仓库副本+独立 cwd 上做递归
  hash 快照，并用 audit hook 读 sentinel `.env` 前即失败（禁写文件/起线程/网络/子进程）。
  `tests/test_composition_root.py` 还钉住无模块级 `POOL`/`ENV`/`TOKEN` 单例、组合根
  fail-closed 注入、生命周期 start/stop 幂等/慢停/异常与 `Server.run/shutdown` 可控关闭。

后续阶段的架构约束（M1/M2 继续沿用这些守卫）：

- 依赖方向：`domain` 不 import `app/adapters/runtime/web`；`web` 不直接 import `store`/`mihomo` 具体实现；
- import 副作用：在临时根目录 import 全部模块，断言未新建/写入 `runtime`、未起线程、未联网；
- `domain` 无 IO/环境/直接时钟（AST 检查 `open`/`socket`/`threading`/`os.environ`/`time.time` 等）；
- 模块 ≤1000 行、新函数 ≤80 行、无内联 handler（前端）、schema 版本/迁移守卫、单入口。

## 5. 本轮边界（M0-1）

- 只新增/更新文档、ADR、`tools/baseline_stats.py`、`tests/test_docs.py` 与计划文件；
- 不改 `mihomo_mgr.py`/`server.py`/`index.html`/`static/`/`deploy/`/`pipeline.conf`/`runtime/`/`configs/`；
- 不 tag、不发布、不碰 NAS/生产；危险区清单见 [`docs/APPROVAL_MATRIX.md`](APPROVAL_MATRIX.md)。
