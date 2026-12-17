# mihomo-pool 测试计划与用例映射（RFC v2.1 §7）

> M0-1 文档基线，基线 `master` `28b9c07`。数字由 `tools/baseline_stats.py` 在当前 checkout
> 复算；M0-1 只增文档守卫（`tests/test_docs.py`），M0-2 新增契约快照与架构/状态守卫
> （`tests/test_contract.py`、`tests/test_architecture.py`），不删/弱化任何既有测试。

## 1. 当前计数（item 215 治理边界守卫；基线 `1ddd678`）

`python3 tools/baseline_stats.py` 输出：

| 测试文件 | `def test_` 数 | 主要层次（目标） |
| --- | ---: | --- |
| `tests/test_mgr.py` | 505 | unit + scenario + contract |
| `tests/test_panel_js.py` | 118 | unit + architecture + e2e（panel smoke） |
| `tests/test_api.py` | 108 | contract + scenario |
| `tests/test_listeners_watch.py` | 70 | unit + scenario + e2e |
| `tests/test_docker.py` | 69 | e2e / architecture（部署/安全契约） |
| `tests/test_import_convert.py` | 18 | contract + e2e |
| `tests/test_portpool.py` | 14 | architecture/测试基础设施 |
| `tests/test_env.py` | 10 | contract/config |
| `tests/test_controller.py` | 9 | contract + e2e（假 controller） |
| `tests/test_docs.py` | 8（RFC 基线 5；M0-1 新增 3 条） | docs/security |
| `tests/test_systemd.py` | 4 | e2e/部署契约 |
| `tests/test_contract.py` | 9（M0-2 新增；item 206 追加修复 +1） | contract：35 路由形状/失败码/鉴权/静态边界快照 |
| `tests/test_architecture.py` | 18（M0-2 新增；M1-1 退回修复新增静态守卫负例 1 条） | architecture：路由清单/状态文件清单/包骨架/gate 只读守卫/来源调度字段/import 副作用静态负例 |
| `tests/test_composition_root.py` | 14（M1-1 新增 7 条 + 退回修复 7 条） | architecture：import 无副作用（全树快照/sentinel `.env`/audit hook）、无模块级单例、组合根注入 fail-closed、生命周期 start/stop 幂等/慢停/异常、run/shutdown 可控 |
| `tests/test_skill_contract.py` | 5（item 215 新增） | architecture：三个项目 skill 必填章节/关键词契约 + helper 负例自测 |
| `tests/test_prod_postcheck.py` | 28（item 217 新增 22 条 + item 225 新增 6 条） | scenario/contract/e2e（本地假 API + 子进程）：上线后只读 postcheck 正例、298-vs-23、延迟/超时节点 geo、ipq_enabled=0 解耦、四类边界（历史恢复同步/纯度账本/按来源 diff.analysis/cron 可调度性）、基线/脱敏/profile、端口条目 probe 基线（新部署未 probe 的 {} 合法，基线要求缺失/probe.ok=false/非布尔/probe 非 dict 仍 FAIL，默认基线仅 22001 要求 probe_ok） |
| **合计** | **1007**（RFC §7 基线 827；M0-1 830；M0-2 854；PR-A 854；PR-B 节点地理 866；PR-C 节点级链式 883；PR-D 订阅 cron/调度/diff 24 条后 907，退回修复补 5 条后 912；item 210 退回修复后 919；item 206 追加修复新增 `TestSlowExitIpFallback` 6 条 + 契约 `node_failures` 1 条后 926；item 215 治理守卫新增 skill 契约 5 条 + 历史恢复同步/回滚 2 条 + 多来源 diff API/视图 1 条 + cron 永不匹配接口/保存 3 条 + 纯度关闭来源刷新自动分析 1 条后 938；item 217 上线后生产只读 postcheck 新增 `tests/test_prod_postcheck.py` 22 条后 960；item 221 节点页测速体验新增 `TestSettings.test_test_parallel_default_validation_and_persist`、`TestNodeTestConcurrency` 4 条、`TestNodeGeoDecoupled.test_analyze_delays_scope_keeps_purity_ledger_and_old_info_ts_when_off`、`TestNodeTestParallelApi` 2 条、`TestNodeTestUx` 5 条，合计 13 条后 973；item 225 端口条目 probe 基线修复新增 6 条后 979；item 226 后台自动测速 geo 有界跟随补齐新增 `TestAutoGeoFollowup` 6 条后 985；item 228 单节点测速延迟可见性新增 `TestScopedDelayVisibility` 6 条与 `TestNodeTestUx.test_finished_state_releases_after_successful_refresh` 1 条，合计 7 条后 992；M1-1 新增 `tests/test_composition_root.py` 7 条后 999；M1-1 退回修复新增组合根 7 条 + 架构静态负例 1 条后 1007；以当轮 `run_all.py` 实际输出为准） | `run_all.py` 顺序加载 16 个模块（M1-1 新增 `test_composition_root`） |

M0-1 新增 3 条 `test_docs.py` 文档守卫，M0-2 新增 `tests/test_contract.py`（8 条）与
`tests/test_architecture.py`（16 条）；PR-A（item 208/210）把本地节点页 6 条渲染/接线用例改为「页面/函数已移除 + 旧 #local 回落 + 后端边界保留」3 条，并新增节点页精简/计数同源 3 条，总数不变；PR-B（item 206）新增 `TestNodeGeoDecoupled` 8 条与 `TestNodeGeoPanel` 2 条，PR-B 退回修复再新增 2 条（合计 12 条），修正了此前遗留的 864 写法（PR-B 落地后实测 866 条）；PR-C（item 207）新增 `TestNodeChains` 13 条（配置保存/重启/清除/非法/多跳/写盘与 reload 回滚、端口条目与 `GROUP_PROBE` 生效一致性、显式 via 优先级、内核 `/proxies` 路径读回与失败态、并发 single-flight、删除剪枝/禁用恢复、status/行字段）、`tests/test_api.py` 2 条与 `TestNodeChainPanel` 2 条（合计 17 条）；PR-D（item 209）新增 `TestCronExpression` 5 条、`TestSourceScheduleAndScheduler` 12 条（来源 cron 字段/重启恢复/错过窗口、到点触发/失败保留旧内容与推进 `next_run`、同来源 single-flight、每轮一次 merge/reload、diff 只分析新增/删节点清四类缓存且落盘不含/其他来源不清/端口条目不变、内容未变不分析、分析失败可见）、`test_api.py` 2 条、`test_import_convert.py` 2 条、`TestSourceCronPanel` 2 条与架构守卫 1 条（合计 24 条），当轮实测 907 条；PR-D 退回修复补 5 条（多来源同批刷新每来源 `diff.analysis` 与顶层聚合、部分失败按来源归属、`add_source` 拒绝永不匹配 cron、`import_url` 永不匹配 cron 拉取前 400，`test_mgr.py` 3 条、`test_api.py` 1 条、`test_import_convert.py` 1 条），当轮实测 912 条；item 215 治理轮新增 `tests/test_skill_contract.py` 5 条（dev/check/release 必填章节/关键词 + helper 负例自测）、`test_api.py` 5 条（历史恢复成功同步/非法与 reload 失败回滚、多来源刷新 API/视图归属、`sources/cron` 与 `import_url` 永不匹配 cron 拒绝且不改原状态）与 `test_mgr.py` 2 条（`set_source_cron` 永不匹配不落盘、纯度关闭时来源刷新自动分析不动旧 `info_ts`/顶层账本）并补强多来源 `sources_view` 断言，当轮门禁实测 938 条；当轮门禁用例总数以 `run_all.py` 实际输出为准
（不得写死旧数字；基线 827 仅作 RFC 映射基准）。M0-2 快照夹具：
`tests/fixtures/api_contract_snapshot.json`、`tests/fixtures/state_files_snapshot.json`。

## 2. 五层测试划分

| 层 | 范围 | 约束/工具 | 目标耗时 |
| --- | --- | --- | --- |
| **unit** | `domain` 纯函数/纯逻辑、presenter/format/store、迁移纯逻辑；假时钟、临时 DB；无网络/无子进程 | 可在 `run_fast.py` 单跑；不引用真实 `runtime/`/环境 | 全套 `run_fast.py` **≤3s** |
| **contract** | 35 路由/36 method+path 快照、鉴权/静态路径、旧导出格式、`status` 冻结字段、旧/新响应差分；进程内 HTTP + 注入 app/假 controller | M0-2 起用 `make_handler(app)` 注入 + 临时目录；保留旧响应快照 | 整体纳入完整门禁 |
| **scenario** | 来源 -> 合并 -> 生成 -> reload -> listening -> 保存 -> apply 失败补偿 -> 测速/IPQ -> 调度退避 -> 策略/reconcile/诊断；假 controller/注入时钟/合成订阅；少量真 mihomo 配置校验 | 不依赖真实 NAS/生产；可复现假时钟 | 整体纳入完整门禁 |
| **architecture** | import DAG/无 import 副作用/`domain` 边界/schema/规模预算/无内联 handler/模块图 | AST/静态扫描 + 临时根 import；≤1s（参考） | 纳入 `run_fast.py` |
| **e2e / system** | 真内核、Docker/NAS 脚本决策、`listeners-watch` 少量真 CLI、panel smoke、docs/security；允许 CI 件 | 保留真子进程/真内核用例；环境限制需显式豁免（`MPOOL_ALLOW_SKIP=1`）才可跳 | 纳入完整门禁 |

分层原则：`unittest` 默认跳过算通过是不允许的，`run_all.py` 继续把 **SKIP 当失败**（除非显式
`MPOOL_ALLOW_SKIP=1` 且回执说明未验项）。M1 去 import 副作用后，各测试使用
`tempfile.TemporaryDirectory` 独立根；M5 之后才评估并行（先优化热点）。

## 3. 827 例逐文件映射与不可丢用例

原则：**删一例须有等价更强替代**，每个 PR 列出旧用例 -> 新用例映射；不得以加 `.skip`、删断言、
mock 被测对象或 `|| true` 过关。

### 3.1 `test_mgr.py`（471 -> unit + scenario + contract）

必须保留/等价更强替代的点名项：

- 状态写失败/记录点/唯一记录点（`state_write_failures`/`state_write_last`/`state_write` 投影与后果句）；
- 原子写（tmp+fsync+replace）、`local.json` 半写/坏文件挪 `.broken-<ts>` 证据、`secret` 空文件处理；
- `last_delays.json` 保存失败不抛、mtime/`"x"` 语义；
- 历史写失败不使导入失败、清理并发锁、`_prune` 不删刚写的一份；
- 旧来源迁移（`_ensure_sources_migrated` 等）、来源 id 稳定/重复导入；
- 无候选/IPQ health 全字段、持久状态 sha 不变（配置快照）；
- 端口条目模型/占用/自动分区/apply 失败恢复、国家分区同步/预览零写入、链式探测/建议；
- 内核看护/自动测速/日志轮转/缓存新鲜度/IPQ 新鲜度/进程起点等现有证据口径。

### 3.2 `test_api.py`（98 -> contract + scenario）

- 35 路由的响应/错误/鉴权/静态路径/导入失败/`pick` 409 语义；
- `FakePool`（当前 146 个方法）改由 `make_handler(pool)` / app 注入并保留旧响应快照；
- `/health` 公开、`/api/*` 401、`/api/v1/auth`、`/static/*` 登录前可取与穿越 404、
  `local-node.yaml`/`local-merged.yaml` 边界、`status` 冻结字段（含 `logs`/`auth`/`panel_version`）、
  `settings.ipq_ipapi_key` 原文返回、`portentries` 条目键集合、`sources` 字段；
- `TestDesignGuards`（`ui-audit`/`contrast-check`）与面板版本来源（image/git/mtime）继续保留。

### 3.3 `test_import_convert.py`（17 -> contract/e2e）

- 真 HTTP 桩/代理 opener 隔离坑保留（本机转换器不读环境代理、远端走环境代理）；
- 4 种转换失败原因/回执形状、`import_url` 失败分支保留；
- profile 后缩短等待，但**不纯 mock 丢失败分支**。

### 3.4 `test_listeners_watch.py`（70 -> unit + scenario + 少量 e2e）

必须保留：404/非 JSON/连不上/代理环境/预算超时/状态变化只说一次/`unknown` vs `skipped` 与
fold/tracker/输出/URL 纯函数；目标子进程 `32 -> 6-8`，消掉 `sleep(1.2)`/`sleep(6.0)`（注入时钟；
真本地 HTTP 保留）；退出码是契约。

### 3.5 `test_panel_js.py`（112 -> unit + architecture + e2e）

- 当前 47 个测试函数与 176 处 HTML wiring 断言逐类迁到纯函数/模板/渲染输出（强度不降）；
- auth/members/nodes/zones/freshness 场景全保留；
- 5 个 panel smoke（nodes/zones/freshness/auth/members）合并为单入口多场景
  （`tools/panel-tests.mjs`），43 次 node 子进程 -> **1 次**；
- `TestGlobeWiring` 契约保留（`land.js`/`globe.js` 仍 classic 与加载顺序）；
- `ui-audit.mjs` 覆盖 `static/js/**/*.js`；`test_docs.py` 的 `index.html` 片段断言迁到模板/渲染
  输出，强度不降。

### 3.6 `test_docker.py`（69 -> e2e/architecture）

- 安全/部署契约一项不删：Dockerfile/entrypoint/compose/NAS compose/NAS README/workflows/
  tag-push-deploy/smoke 判据/镜像 revision label/`.dockerignore` 等；
- M0-1 不改任何部署件；M4 前端拆分不得破坏静态资源/镜像冒烟契约。

### 3.7 保留类小套件

- `test_env.py`（10）：`.env` 覆盖优先级/controller 默认端口等保留；
- `test_systemd.py`（4）：unit 前台运行/安装绝对路径/脚本语法/start-stop 走 systemd 保留；
- `test_controller.py`（9）：控制口假 HTTP 开关/错误语义保留；
- `test_portpool.py`（14）：端口段锁/跨 checkout 派生/单进程/释放/debug 保留；
- `test_docs.py`（5 + M0-1 新增）：路由覆盖 README、zone 表列、badge clip、pick 409 提示保留；
  M0-1 新增文档存在性/基线脚本确定性/文档链接完整性轻量断言；迁移后 `index.html` 断言迁模板，
  README/部署文档断言保留。

## 4. 新增测试清单（按 PR 计划落地）

- **迁移输入形状穷举**：空/缺键/半写/损坏/旧 wrapper/未知 schema/旧 `secret`/旧 `ipq`/旧
  `last_delays`；
- **round-trip**：`secret`（非 JSON）、`local` 六键、`last_delays` mtime/`"x"`、`source_meta`
  （`ts_source` 三态）、`ipq` 三键/TTL、`.prune-state` 文件唯一权威；
- **回滚期间旧文件更新检测**（manifest/hash/mtime）与**回滚后再升级**策略；
- **导出崩溃点一致性**：每个旧文件写完但 manifest 未写、manifest 写前/写后、正常导出后再启动
  不误判、pending/outbox 重启重试、旧文件缺失/多出/被删；
- **`probe_samples` 保留上限/清理**（200/7 天/500,000）与 `events`/`decisions` 保留期；
- **SQLite 锁/磁盘错/只读/WAL checkpoint/并发命令**、DB 提交失败/导出失败/只读卷；
- **settings + zones 原子性 / apply 失败补偿**（跨表同事务或补偿）；
- **legacy export 失败重试**与 dirty/outbox 上报；
- **调度假时钟/退避/风暴/single-flight**（auto test / supervise / reconcile vs reload）；
- **健康状态机/策略滞回/无候选/unknown/IPQ 缺失**（EWMA、quarantined、dead、滞回 100ms/20%、
  冷却 60s、`degraded` 保留上次）；
- **diagnose 诊断码与脱敏**（未知≠正常、固定语义、事件/决策脱敏）；
- **API 快照**（35 路由关键响应/错误/鉴权/静态路径/冻结字段）；
- **订阅 cron 与节点 diff（item 209）**：5 段 cron 解析/校验/本地时区边界/周几 0/7；`sources.json` 调度字段持久化、旧记录宽容、重启重算并跳过错过窗口、写盘失败回滚/可见；假时钟到点触发、未到点不触发、失败保留旧来源/合并内容并推进 `next_run`、同来源 single-flight、每轮 merge/reload 一次；diff 新增节点无延迟也分析（scoped）/同 IP 复用/未变 0 新外呼/内容未变不分析/分析失败不编造；多来源同批刷新每来源 `diff.analysis` 只统计该来源新增（未变来源 0/0/none，部分失败按来源归属），顶层保持整批聚合；删除节点清 `ipq.json`/`last_delays.json`/`disabled_nodes.json`/`node_chains.json` 且落盘不含，其他来源仍存在时不清，端口条目与其他来源不受影响；`POST /api/v1/sources/cron` 成功/400/409 与 `import_url` 可选 cron 非法或永不匹配（如 `0 0 31 2 *`）在拉取前 400 不拉取不落盘、`add_source` 直接拒绝永不匹配 cron 无副作用；面板来源行 cron 输入/保存/清空/展示/错误与导入表单 cron、刷新 diff 摘要；
- **节点级链式（item 207）**：节点页配置/清除并持久化 `runtime/node_chains.json`；自串/循环/超 4 跳/不存在/禁用/provider 拒绝；写盘/reload 失败回滚并进 `state_write`；配置生成注入 `dialer-proxy` 使 random/sticky/specify/`GROUP_PROBE` 走链式；端口条目 chain 模式显式 via 优先、显式 via 尾链与 members/via 语义不变；链式无效条目明确跳过；单节点/全量/自动测速走链式端到端延迟，路径从内核 `/proxies` 读回（缺失/不符/不可用/超时均失败不冒充）；并发 single-flight；禁用/删除节点清理恢复；接口/路由/状态快照与架构守卫同步；
- **节点地理（item 206）**：有延迟节点出口 IP/国家/城市/经纬度落 `ipq.json` 与 `/api/v1/nodes` 并重启保留；同 IP 复用一次外呼；6h/48h 缓存命中计次与 `ip_ts/info_ts` 不变；失败/超时/预算/上限/零结果不编造、保留旧情报且 `ipq_health.geo` 可见；无延迟/已删节点不请求不残留；旧 `ipq.json` 兼容与缺经纬度补查；`ipq_enabled=0` 地理仍运行且不调用四源；globe 实测/估算/未定位与节点页顶层 `lat/lon`；**追加修复**（`TestSlowExitIpFallback` 6 条 + `test_panel_js` NODE_GEO_DRIVER 断言 + contract `node_failures` 1 条）：固定多端点顺序回退且拒绝 HTML/空回执、IPv6 可认；慢节点（含 `delay_ms>max_ms`、`availability=timeout`）仍在候选并获自适应超时（8–15s，按延迟 3×）；全端点失败不编造/不覆盖旧记录/不写成功缓存/下一轮重试，逐节点 `geo.node_failures` 记录尝试端点与错误类别；每节点尝试上限 16.5s 且慢/失败节点不挤光全局 45s 预算；`skipped_budget` 与探了没探到分开计数/文案；节点页未定位延迟节点可见「未定位」+ title 逐节点原因、不拿 `region:*` 估算坐标冒充实测、延迟数值与超时文案不误导；
- **后台自动测速 geo 跟随补齐（item 226）**：`TestAutoGeoFollowup` 6 条：首轮 `partial+skipped_budget=9+缺 1 个延迟节点` 时后台自动循环按 `check_ip_quality(scope=有延迟节点)` 跟随一次补齐到 `geo.last_status=ok/failures=0/skipped_budget=0/node_failures={}` 且全部延迟节点实测 IP/geo，只测一次延迟、日志 `auto-geo follow-up i/2: ...`；首轮已 ok 且全覆盖不触发；`runtime_ok=False`（含测速后变 false）不触发；真实探测失败（探不到出口 IP）保留 partial/fail、`geo.failures` 如实累计、`node_failures`/原因可见、不编造节点记录、无进展即停不无限循环；有进展继续、最多 2 次 follow-up（总 3 遍）且第 2 次无进展即停；`ipq_enabled=0` 时真实 `check_ip_quality(scope=...)` 补齐仍不改写旧纯度 `info_ts`/纯度分与顶层纯度账本（只写 `geo` 子视图）；
- **architecture**：import/副作用/依赖方向/domain 无 IO/模块规模/函数规模/单入口；
- **前端模块**：语法（Node 20+26）、import 图存在/无裸模块名/无外网 URL、无内联 `on*=`、
  MIME、路径穿越、登录前静态 JS 可取、auth smoke ESM 登录/刷新/401。

## 5. 门禁与耗时目标

- **门禁入口**：仓库根 `pipeline.conf` 的 `gate` 一条命令跑全部层：
  `.venv/bin/python tests/run_all.py && node tools/ui-audit.mjs && node tools/contrast-check.mjs`；
  三条缺一不算绿；用例数/检查项/对比度组数以当轮输出为准，不写死数字。
- **SKIP 仍失败**：`run_all.py` 把跳过用例逐条列出并退出 1，只有显式 `MPOOL_ALLOW_SKIP=1` 可豁免
  （回执须写明未验项）。
- **耗时目标**（参考机器记录中位数与规格）：
  - 完整门禁目标 **≤25s**（参考机器中位数/规格），**15s 为理想目标不作硬门禁**；
  - 去重热点参考：panel 43 次 node 子进程（15.4s -> 1.5s 目标，M4-2 目标 ≤2s）、listeners
    32 子进程 + `sleep`（19.1s -> 4s 目标）、import_convert 7.7s、docker 6.0s、mgr 11.8s；
  - 新增 `tests/run_fast.py`（unit+architecture）目标 **≤3s**，非合并判据；
  - `run_all.py` 支持 `--list-layers`/按层过滤（默认全跑）、保留失败摘要；JSON/JUnit 可选；
  - 并行仅 M5 后可选（先优化热点），不得靠删测试换时间。
- **反作弊/不变量**：断言只许增；确需改断言在 plan 逐条说明原因并给等价更强替代；不得删断言/
  加 `|| true`/`exit 0`/注释检查；每次 PR 门禁 + 契约快照绿；合并前检查轮独立复跑。

## 6. 验证与验收（M0-1 本轮）

- 三条门禁现跑全绿、0 skip；用例数与检查项以当轮输出为准；
- 新增 `tests/test_docs.py` 轻量断言：M0-1 文档齐全、`tools/baseline_stats.py` 可运行且确定性、
  文档内相对链接可达；保留既有 5 条断言；
- 不改运行代码/测试行为（除 `test_docs.py` 新增文档守卫）；不碰危险区/生产；不 tag。
