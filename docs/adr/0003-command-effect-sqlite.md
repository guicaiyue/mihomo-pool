# ADR 0003：Command / Effect、SQLite WAL 与失败/补偿语义

- 状态：已采纳（RFC v2.1，2026-12-16；M0-1 落文档）
- 关联：[`docs/ARCHITECTURE.md`](../ARCHITECTURE.md)、[`docs/STATE_MIGRATION_MATRIX.md`](../STATE_MIGRATION_MATRIX.md)

## 背景

当前所有状态变更散落在 HTTP 路由与 `Pool` 方法中，`Pool._lock` 是进程级 `RLock`；部分路径在锁内做
网络/长等待（`reload()` 持锁含 `ensure_running` 最长 ~20s、`ctrl.load_config`；`refresh_delays`
外层锁内调 `check_ip_quality`；`probe_chain` 全程持锁做 controller 网络 I/O）。状态写入是直接
`open(path,"w")` 或 tmp+replace 多文件分散写，失败补偿靠单点代码。

## 决定

### 1. Command（唯一状态变更入口）

- 必须单事务短事务：`BEGIN IMMEDIATE`；只做校验、改 DB、追加 `events`/`decisions`、写
  outbox/export dirty，然后提交并返回同步回执。
- 事务内禁止：网络、subprocess、长文件读写、`sleep`、controller 调用、探测/测速/内核操作。
- 进程级写锁 + 单写 connection 串行化写；**先采用单写锁方案，不引入独立 actor 线程**。
  若后续 profile 证明写竞争或需要异步 job，再引入队列/CommandBus 升级；CommandBus 语义固定为
  “唯一入口 + 事务边界 + 事件记录”。

### 2. 并发与 SQLite 连接模型

- WAL 模式、`busy_timeout`、`foreign_keys=ON`；
- 写：单写 connection，受进程级写锁保护；
- 读：每请求/每线程独立只读连接（URI `mode=ro`），不跨请求持长读事务；不把单连接
  `check_same_thread=False` 共享给多线程；
- DB/WAL/SHM 文件权限 `0600`；库文件 `runtime/state.sqlite3`（避开 mihomo 的 `runtime/cache.db`）；
- 明确 checkpoint 策略（自动 checkpoint + 关停/受控 checkpoint，避免长读事务阻塞清理；M2-1 测试钉住）；
- **单容器假设**：同一 DB 禁止多进程同时打开（需文件锁或部署边界保证），文档显式声明。

### 3. Effect / Job

- 由 effect runner/job 执行、可被 scheduler/reconcile 复用：原子写 `configs/source.yaml`、
  `runtime/config.yaml`、`configs/local-node.yaml`；`POST /configs` reload；`ensure_running`；
  listener 重建；来源拉取/转换；全量测速；IPQ 探测；链式探测；历史清理/加载；导出 old JSON /
  outbox；reconcile 动作。
- HTTP 可同步等待 job 完成以保持现有同步 API 回执，但**不持状态写锁等待**；job 结果通过命令落库。
- 写派生产物一律 tmp + fsync + `os.replace`（原子写）；成功后才 reload；失败不污染上一份。

### 4. 失败补偿与兼容语义

- 保留 `save_port_entry` 的“apply 失败恢复旧 entries 再保存”与 `sync_country_zones` 的失败恢复；
- 明确“提交前预校验 + 提交后补偿/最终提交”；保持回执键 `applied/saved/write/skipped`；
- `settings.country_bindings` 与自动条目 `auto_country` 跨表变更同事务或补偿，回滚用例覆盖；
- 保留 `state_write_failures`、`state_write_last`、`status.state_write`、`status.state_errors`、
  `status.state_history` 的字段结构与语义（若必须变需主人审批，见契约变更）；
- 读坏文件：挪 `*.broken-<ts>` 留证据并报 `state_errors/state_history` 等价信息；schema 未知/解码失败/
  迁移校验失败 fail-closed，不以空状态启动覆盖旧数据；
- 写：DB 事务提交 + events/decisions + outbox（含 legacy 导出待办）；提交后导出失败必须保留 dirty/
  outbox 并在回执/`state_write` 显示、后台重试；禁止“DB 已改、旧 JSON 未改”静默存在；
- 历史写失败不使导入失败（`written:false`/`write_error`/`reason`）；`last_delays` 保存失败不抛（记录）；
- 写失败类型测试覆盖：DB 提交失败、导出失败、WAL/磁盘满、只读卷、并发写；错误映射到现有回执/
  `state_write`。

### 5. 进程态与持久态

- 进程态（不迁 DB）：`core_health`、`auto_health`、`ipq_health`、`log_health`、`started_ts`、
  `_last_probes`（`PROBE_STATE_TTL_S=600`）、`panel_version` 缓存等运行期指标；重启语义与新进程一致。
- 持久态（迁 DB）：`last_delays_ts`、`source_meta`、设置、条目、禁用、ipq 三缓存、local 身份/
  `cf_base`、secret、sources、历史索引（如做）；`.prune-state.json` 例外为同目录保留文件唯一权威，
  DB 不双写。
- `node_health.state` 区分 unknown/无样本、`"x"`、IPQ 关闭/无数据、样本陈旧；不默认 healthy/dead。

### 6. 调度与 single-flight

保留 `_auto_loop` 1s 等待、`SUPERVISE_INTERVAL_S=5`、重启退避 10s..300s、`CORE_LOG_CHECK_S=60`、
`auto_test_s`、`PROBE_STATE_TTL_S=600`；全部可注入时钟/配置；reconcile 与 HTTP reload 单飞，避免同时
重启/加载内核；自动测速轮次/风暴/退避需测试（见 `docs/ARCHITECTURE.md` §3.5）。

## 后果

- 写入路径统一、短事务、可重试/可补偿；HTTP 长操作不再阻塞状态写锁；
- 过渡期仍需 legacy 写穿，回滚一致性由 ADR 0004 的 manifest/outbox 机制保证；
- 引入 SQLite 后须遵守单容器与单写者假设；多进程/多容器共享 DB 不在 v1 支持范围。
