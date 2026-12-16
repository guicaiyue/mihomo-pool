# PR-C 节点级链式配置 + 链式端到端延迟（item 207）

> 分支 `feat/pr-c-node-chain`，从 `master` / `origin/master` `cab9a8b939bec21a94bdcea846fe6d36f3104ecf` 切出。只推 `origin`（`guicaiyue/mihomo-pool`），不碰 `upstream`，不推 `master`。
> PR：<https://github.com/guicaiyue/mihomo-pool/pull/137>（base `master`，实现提交 `2a03263`）。
> 任务书：`/home/xirizhi/.orca/bots/mihomo-pool/scratch/pr-c-spec.md`；item 207，RUN `509f61e3-3981-43c8-8389-a9d138b27dd8`，关键交接键 `mihomo-pool:item-207:cab9a8b:fix-merged`。本轮只做 PR-C（item 207），不碰 item 209（PR-D），不 tag、不发布。

## 加载记录

- `mihomopool-dev` → `pipeline-dev` → `leader` → `neat-freak`

（按实际 `skill` 工具加载顺序；交棒前与回执「已加载」逐项一致。）

## 基线（动手前实测，2026-12-16/17）

- 分支起点：`master` = `origin/master` `cab9a8b939bec21a94bdcea846fe6d36f3104ecf`；工作分支 `feat/pr-c-node-chain`。
- 门禁现跑（当轮输出）：
  - `.venv/bin/python tests/run_all.py` → `866/866 passed`，`OK`，0 skip（66.568s）；
  - `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`；
  - `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。
- 现状（代码实际）：
  - 节点页只有 6 列（节点 / 延迟 / 出口 IP / 地理位置 / 状态 / 操作），操作列只有行内启停；没有节点级链式配置接口/状态文件；`/api/v1/nodes/test` 忽略 body 全量测速；`refresh_delays()` 走 `HUB-PROBE` 组的 `group_delay`，未针对配置链式读取内核 `dialer-proxy` 校验路径。
  - 端口条目已有 `chain` 模式（`members[0]` 经 `via`，生成 `POOL-<port>-CHAIN` 代理，`port_entries` 的 `members`/`via` 语义不动）与一次性 `POST /api/v1/chains/probe`（临时下发、从 `/proxies` 读 `dialer-proxy`、用完清理、不写持久状态）。
  - 自动取路 `resolve_path()` / `_ensure_path_proxy()` 会为慢节点动态生成 `AUTO-*` 代理；节点级链式需要优先于它，且不能把配置链式失败静默退回直连。
  - 路由基线：33 唯一 `/api/v1` 路径 / 34 method+path（13 GET + 21 POST，共用 `/api/v1/settings`）；状态文件常量快照不含 `node_chains.json`。

## 方案选择与语义（自主执行依据）

主人 2026-12-17 明确要求「节点页每个节点可配置链式（目标←中转），配置后测速测的是链式路径端到端最终延迟；端口条目引用该节点也必须走链式，不能面板显示链式、实际直连」，并授权本批项目内可逆自主（只改本仓库代码/测试/文档，可逆，基线 SHA `cab9a8b`）。方案不改 `port_entries` 的 `members`/`via` 字段语义，不删旧接口/旧字段，不碰 danger/生产/NAS/部署件。

### 1. 持久状态选型：`runtime/node_chains.json`

- 新状态文件，与 `port_entries.json`、`disabled_nodes.json` 平级；**不把节点级链式混进 `port_entries`，也不混入 `chains/probe` 临时状态**。
- 结构：`{"chains": {"<目标节点名>": {"via": "<中转节点名>", "updated_ts": <epoch 秒>}}}`。
- 旧数据/缺失宽容：文件不存在 = 无配置；也接受裸映射 `{目标: 中转}` / `{目标: {"via": ...}}` 读入并规范成新结构；坏 JSON/读不出来走现有 `_read_state_json`：原文件挪 `.broken-<ts>` 留证据、记进 `state_errors`，本次按空配置启动。
- 写盘：`_persist_state` + 原子写（tmp+fsync+replace）；失败记进 `state_write`（文件 `node_chains.json`，后果句「重启后会退回上一份：节点级链式配置只在内存里生效」），**动作回滚**：内存保持旧配置、磁盘保持旧文件，接口返回可读错误（不悄悄生效）。
- 写盘成功后再 `reload()` 生效；`reload()` 失败时把内存与文件都回滚到上一份并返回可读错误（`已回滚` + 重载失败原因），不留下「盘上改了、内核没生效」的假成功。
- 链式测速结果属于运行态证据，只放进程内存（`chain_delays`），不写进 `node_chains.json`；重启后链式配置保留，测速结果回到「待测/未测」，等下一轮自动/手动测速从内核重新读回路径。旧 `last_delays.json` 中目标节点的旧值在保存/清除链式时清掉，不把旧链式延迟标成直连延迟。

### 2. 多跳 / 循环 / 非法语义

- 支持**多跳**：目标 ← 中转 ← 更上游中转，通过给链上的每个节点配置 `node_chains` 自然拼成 `A ← B ← C`；最多 **4 跳**（`NODE_CHAIN_MAX_HOPS = 4`，与 `chains/probe` 跟随 `dialer-proxy` 的上限一致），超过拒绝并说明原因。
- 保存时校验（400/409 可读原因）：
  - 缺目标名 / 目标=中转 / 成环（A←B 且 B←A…）/ 超过 4 跳 / 非法参数 → 400（`ValueError`）；
  - 目标不存在或已停用 → 409；中转不存在或已停用 → 409；目标或链上节点由 `proxy-providers` 提供、运行配置里没有可注入 `dialer-proxy` 的定义 → 409。
  - 目标/中转必须是当前池里存在且未禁用的节点。
- 清除：`via` 为空或 `clear:true` → 删除该目标配置；磁盘/内存/重载一致。
- 禁用/删除：
  - 节点被**禁用**或临时不在当前池里：配置保留但显式无效（`effective=false`，原因「目标/中转节点已停用/不在当前池里」），不注入 `dialer-proxy`，不测直连当成功；端口条目引用该目标时明确跳过并写原因；节点恢复启用/回到池里后按原配置自动恢复（reload 时重新判定）。
  - 节点从来源里**删除**（既不在节点池里、也不在禁用名单里）：reload 成功后剪掉它的链式配置并尽量落盘；写盘失败记 `state_write` 并保持内存与盘一致（保留旧配置、显式无效），不残留旧链式延迟。

### 3. 生效一致性（核心）

- 生效机制：在生成运行配置时（`_phase2_doc` 开头，覆盖 `reload()` 与 `apply_port_entries()` 两条生成路径），按 `node_chains` 计算每个目标的链路径，给链上每个非叶子节点在运行配置的 `proxies` 定义里注入 `dialer-proxy: <下一跳>`（复制/修改只在内存中的运行配置，不动 `configs/source.yaml` 来源文件）。这样**所有引用该目标节点的出口路径**——`GROUP_PROBE` 测速组、端口条目的 random/sticky/specify 组与 IN-USER/IN-PORT 规则、以及端口条目 chain 模式的 via 尾链——都真正走链式拨号；未配置节点的直连定义不变。
- 自动取路优先级：节点配置了有效链式时，`resolve_path()` 返回配置的链路径，`_ensure_path_proxy()` 直接返回该节点名（运行配置已注入链），不再用自动估算路径覆盖；配置无效时也不退回自动链式/直连。
- `GROUP_PROBE` 组排除链式无效（`effective=false`）的目标，避免 IP 探测/全量测速走直连；主池端口监听由 `PORT-*` 入口引用目标代理，目标代理已被注入或被条目跳过。
- **节点级 via 与端口条目 chain 模式并存规则**：
  1. 端口条目 `chain` 模式显式 `via` **优先于**落点节点的节点级链式：该条目复制落点字段后 `dialer-proxy` 用显式 via（不套用落点自身的节点级 via）；端口条目 `members`/`via` 字段语义不变，既有 chain 模式行为不回归。
  2. 显式 via 自己有节点级链式时，作为尾链生效（via 代理定义已注入 `dialer-proxy`）。
  3. 其余目标节点的节点级链式对所有端口模式（random/sticky/specify）与 `GROUP_PROBE` 生效。
  4. 链式无效时（目标或中转被禁用/删除/不存在/provider 无定义），引用该目标或作为 via 尾链的条目明确跳过（`skipped_entries` 原因含「节点链式不可用」），不生成指向直连的条目；`GROUP_PROBE` 同样排除。
- 测速路径与真实流量同源：测速用同一份已注入 `dialer-proxy` 的运行配置；测速结果的路径**必须从内核 `GET /proxies` 读回 `dialer-proxy` 链**并与配置路径比对，`path_source="kernel"`。内核没有预期 `dialer-proxy` / 内核路径与配置不符 / 读不到 `/proxies` 时，链式测速记为失败（`chain_delay_ms=null`、`chain_error` 明确原因、`delay_ms` 不记直连成功），绝不拿请求参数/持久配置冒充内核路径。

### 4. 测速口径（单节点 / 全量 / 自动一致）

- 配置了链式的节点：单节点测速、`测速全部`、自动测速（`_auto_loop` -> `refresh_delays()`）都测端到端链式延迟；成功时 `/api/v1/nodes` 的 `chain_delay_ms`（与延迟列）是该值，`chain.path` 来自内核 `/proxies`、`path_source="kernel"`。
- 未配置节点保持原直连测速/展示；`refresh_delays()` 全量回执仍是 `{节点: 延迟}` 映射，保留 `count/measured/usable/delays_ts/delays_age_s` 等既有字段；scoped 测速只更新请求节点。
- `/api/v1/nodes/test` 扩展 body：`{}` 全量兼容；`{"node": "<名>"}` 单节点；`{"nodes": ["<名>", ...]}` 指定名单。非法类型/空名 → 400；未知/停用节点 → 409。单节点按 `proxy_delay_detail` 测该节点（走其 `dialer-proxy`），多节点按名单逐个测，全量仍走 `GROUP_PROBE` 的 `group_delay`。
- 并发 single-flight：同一范围并发测速共享同一轮结果（不重复打内核/不互相覆盖）；不同范围并发或配置变更遇到正在测速时返回明确的「测速正在进行中」错误，不并发互相覆盖；并发测试钉住只调用一次。
- 链式测速失败各态（中转禁用/删除/不存在、内核不可用、超时/无延迟、写盘/reload 失败、`/proxies` 没有预期 `dialer-proxy`、路径不一致）都有明确 `chain_error`/`chain.status=fail`，面板和接口可见；不把直连成功/超时当链式成功。

### 5. 接口 / 状态 / 路由变更（只增不改）

- 新增路由：`POST /api/v1/nodes/chain`，body `{"node": ..., "via": "<中转>"}` 配置/修改；`{"node": ..., "via": "", "clear": true}`（或 via 空）清除。成功回执 `{"ok":true, "node", "via", "cleared", "chain": {...}, "chains": {...}, "saved": true, "write": null, "reload": {...}}`；非法 → 400/409，写盘/reload 回滚并报原因。
- `POST /api/v1/nodes/test` 扩展 `node`/`nodes`，成功回执保留旧字段（`delays/count/ipq/total/measured/usable/max_ms/delays_ts/delays_age_s`）并新增 `scope`（列表，全量为 `[]`）与 `chains`（本轮链式测速证据）；`{}` 全量兼容。
- `GET /api/v1/nodes` 每行保留旧字段，新增顶层 `chain`（对象或 `null`：`via/path/effective/status/error/delay_ms/path_source/measured_ts`）、`chain_delay_ms`、`chain_path`（内核读回路径数组）、`path_source`、`chain_error`；合并行同步带出。`GET /api/v1/status` 新增 `node_chains` 概要（`configured/effective/broken/chains[]`）。旧字段/旧语义不变。
- 路由计数有意更新：`POST /api/v1/nodes/chain` → **34 唯一路径 / 35 method+path（13 GET + 22 POST）**；同步 `docs/API_CONTRACT.md`、`tests/fixtures/api_contract_snapshot.json`、`tests/test_contract.py` 的 `ROUTE_SPECS`/失败场景/快照、`tests/test_architecture.py` 路由计数守卫、`README.md`、`docs/TEST_PLAN.md`、`docs/ARCHITECTURE.md` 当前计数。
- 新状态文件 `runtime/node_chains.json` → 同步 `docs/STATE_MIGRATION_MATRIX.md`、`tests/fixtures/state_files_snapshot.json`（代码常量/必含名字/矩阵名字）、`tests/test_architecture.py` 状态清单守卫。
- 面板接线：节点页操作列保留启停，新增「测速」「链式」按钮（仍 6 列）；页面底部的「节点链式」块可选择目标/中转、保存/清除/测速，展示当前 via、链路径、内核路径来源、链式延迟或失败原因；行内延迟格标「链式」并在 title 给出路径与来源；不新增裸颜色/非法圆角字号/阴影/emoji。

### 6. 测试与反向验证（先红后绿）

- `tests/test_mgr.py` 新增 `TestNodeChains`：
  - 保存/重启保留/修改/清除/非法（缺字段、自串、循环、多跳超限、不存在、禁用、provider 拒绝）；
  - 写盘失败回滚（state_write 记录、内存与盘一致）、reload 失败回滚；
  - 配置生成：目标节点代理注入 `dialer-proxy`；端口条目 random/sticky/specify 引用目标走链式；端口 chain 模式显式 via 优先且不回归；via 自身链式尾链；链式无效条目明确跳过、`GROUP_PROBE` 排除；
  - 假 controller：单节点/全量/自动测速走 `dialer-proxy`（断言实际调用与延迟），无链式直连不变；内核 `/proxies` 读回路径 `path_source=kernel`；内核没给/给错 dialer-proxy 时记为失败不冒充；内核 `/proxies` 读失败/内核不可用/超时/中转禁用删除各态明确报错；
  - 并发 single-flight（同范围只调用一次、结果一致；不同范围/配置变更明确拒绝）；
  - 禁用节点失效与恢复、删除节点清理；
  - 反向验证：去掉内核路径校验/不注入 `dialer-proxy` 时对应用例红，还原复跑绿并记录。
- `tests/test_api.py` 新增路由用例：`/nodes/chain` 成功/清除/缺字段 400/未知 409/写盘失败回执、`/nodes/test` 单节点/名单/非法类型/停用、nodes 行链式字段。
- `tests/test_panel_js.py` 新增 `TestNodeChainPanel`：链式状态文案（有效/无效/失败原因/内核路径来源）、操作列按钮与 6 列不变、保存/清除/单节点测速接线。
- `tests/test_contract.py` + 快照：新增路由形状/失败场景，nodes 新字段，status `node_chains`。
- `tests/test_architecture.py`：路由 34/35（13 GET + 22 POST），状态文件常量与矩阵名字。
- 文档：`docs/API_CONTRACT.md`、`docs/STATE_MIGRATION_MATRIX.md`、`README.md`、`docs/TEST_PLAN.md`（修正 PR-B 遗留 864→当前实际数并记本轮新增）、`docs/ARCHITECTURE.md` 当前计数、本 plan；`docs/INTELLIGENCE_DEFAULTS.md` 如涉及不改默认值则注明不涉及。

## 面板交互

- 节点页 6 列与紧凑样式不变；操作列新增「测速」「链式」两个 mini 次级按钮，保留启停。
- 「链式」按钮打开页内「节点链式」块并预选该行目标节点；可选中转（已禁用节点不进选中转）、保存/清除，状态区展示当前目标←中转、链路径、`path_source`、链式延迟或错误原因。
- 「测速」按单节点调用 `/api/v1/nodes/test`（合并行按各行真实节点名单走 `nodes`）；结果失败或链式失败标红 toast，并在表中显示链式失败原因。
- 延迟列/状态对配置链式的节点标「链式」；title 写明内核读回路径与来源，失败不显示为直连成功。

## 产品体验最终检查方式、隔离环境与端口条目边界

- 发布阶段（走发布单 211）上线后：先只读核 `GET /api/v1/nodes?dedupe=0` 的链式字段、`GET /api/v1/status` 的 `node_chains`；节点页确认操作列「测速」「链式」入口与链式状态展示。
- 产品体验复验在**隔离同版本可写环境**做（不碰生产）：
  1. 取本 PR 合并后同版本提交，在 `/tmp` 建一份独立 checkout/worktree 副本（不带生产 `runtime/`、`configs/`、`.env`；从本机拷或软链 `bin/mihomo` 作为内核二进制，使用真实 mihomo 同版本）；
  2. 用独立 `.env`/环境变量启动：`MPOOL_PORT=18006`、`MPOOL_CONTROLLER=127.0.0.1:19095`、`MPOOL_LOCAL_PORT=17893`、`MPOOL_LOCAL_VLESS_PORT=27990`、`MPOOL_CFWS_PORT=18443`、`MPOOL_IPQ_PORT=17894`、`MPOOL_TOKEN=<隔离实例专用随机 token>`、`MPOOL_PORT_RANGE=23000-23999`（避开生产 22000-22999 与本机默认段），`configs/ports.conf` 写 `range = 23000-23999`；
  3. 导入测试来源（至少 2 个可测节点：目标 A、中转 B）；在节点页给 A 配置链式 via=B → 点「测速」记录链式端到端延迟与路径 `A ← B`/`path_source=kernel` → 清除链式再测一次，对比直连与链式延迟；重开面板/重启隔离实例确认配置保留；
  4. 建一条引用 A 的端口条目（random/sticky/specify 任一）验证生效一致性；另建一条 `chain` 模式条目（落点 A、显式 via=B'）验证显式 via 优先且 `members/via` 语义不变；
  5. 失败态各测一次：停用 B 后 A 的链式显示明确无效原因且引用 A 的条目跳过（不静默直连）；恢复 B 后恢复链式；确认 `runtime/node_chains.json` 与 `runtime/config.yaml` 的 `dialer-proxy` 一致。
- **端口条目边界**：节点级链式是节点身份上的持久配置（`runtime/node_chains.json`）；端口条目 `chain` 模式仍是条目自己的落点+显式 `via`（`runtime/port_entries.json` 的 `members`/`via` 语义不动）。两者并存时端口条目显式 `via` 优先于落点节点级链式；节点级链式对其余模式与 via 尾链生效。隔离环境只用 23000-23999 端口段，不碰生产 22000-22999、不碰 NAS compose/.env/`MPOOL_TAG`、不删生产数据。
- 生产只读核对：`GET /api/v1/nodes` 链式字段存在（无配置时 `chain:null`）、`GET /api/v1/status` 的 `node_chains` 与旧字段不回归；不在生产做可写复验。

## 回滚

- 仓库内纯代码/测试/文档可逆改动：`git revert` 本 PR 提交即可；新增的 `runtime/node_chains.json` 是独立可选状态文件，旧版本不读取也不受影响；回滚后旧版本忽略该文件，端口条目/设置/来源不变。
- 不涉及状态迁移、危险区（生产端口段、NAS compose/.env/`MPOOL_TAG`、部署脚本、`MPOOL_TOKEN`、`bin/mihomo`）、不删数据、不 tag/发布。

## todo

- [x] 1. 写 plan（本文件）与加载记录；记录基线门禁数字；从 `master` 切工作分支。
- [x] 2. 状态层：`runtime/node_chains.json` 读/写/坏文件/旧格式/写盘回滚，`STATE_WRITE_CONSEQUENCE`、矩阵与快照/守卫同步。
- [x] 3. 后端链式模型：校验（自串/循环/多跳上限/禁用/不存在/provider）、`_apply_node_chains` 注入 `dialer-proxy`、自动取路优先级、端口条目共存规则与跳过、GROUP_PROBE 排除、删除/禁用清理。
- [x] 4. 测速与内核路径读回：`refresh_delays` scoped/全量/自动同口径、`/proxies` 路径校验、失败态、single-flight、`/nodes/test` 扩展、`/nodes` 行字段、status `node_chains`、`/nodes/chain` 路由。
- [x] 5. 面板：操作列测速/链式按钮（保留启停与 6 列）、节点链式块保存/清除/测速/状态/失败原因、延迟格链式标识与 title。
- [x] 6. 测试先红后绿：`TestNodeChains`、API、面板、契约快照、架构守卫、反向验证并记录。
- [x] 7. 同步文档与计数：API_CONTRACT、STATE_MIGRATION_MATRIX、README、TEST_PLAN（修正 864→实际数）、ARCHITECTURE、本 plan。
- [x] 8. 三条门禁现跑全绿 0 skip（L2 界面回归连跑 ≥3 次）；加载 `neat-freak` 清场；核对加载记录一致；提交推 `origin` 工作分支并附 `mihomopool.check` 事件回执。

## 结果（2026-12-17）

### 改动摘要

- `mihomo_mgr.py`：新增 `NODE_CHAIN_MAX_HOPS=4`、`runtime/node_chains.json` 读写/宽容旧格式/坏文件 `.broken-*`/写盘回滚、`set_node_chain`（目标/中转存在&未禁用、自串/循环/超 4 跳/缺字段 400、provider/未知/停用 409、写盘/reload 失败回滚并进 `state_write`）、`_apply_node_chains`（在运行配置 proxy 定义注入 `dialer-proxy`）、多跳/禁用/删除剪枝与显式无效、`refresh_delays(timeout_ms=None, nodes=None)` scoped/全量同口径、`_chain_kernel_paths` 从内核 `/proxies` 读回 dialer-proxy 链并比对、链式失败不记直连成功、single-flight（同范围共享结果、不同范围/配置变更 409）、`/nodes` 行链式字段（含合并行）、`status.node_chains`。
- `server.py`：新增 `POST /api/v1/nodes/chain`（配置/清除）；`POST /api/v1/nodes/test` 支持 `node`/`nodes`（非法/空名单 400，未知/停用 409）并回 `scope`/`chains`。
- `index.html`：节点页 6 列不变，操作列新增测速/链式按钮（保留启停）；页内「节点链式」块（目标/中转/保存/清除/测速/状态与失败原因）；延迟格标「链式」且 title 写内核路径来源；`nodeChainStatusText/chainPathText/nodeChainTestError/runNodeTest/saveNodeChain/clearNodeChain/renderNodeChainOptions` 等。
- `tests/test_mgr.py`：新增 `TestNodeChains` 13 条；`tests/test_api.py` 新增路由用例 2 条；`tests/test_panel_js.py` 新增 `TestNodeChainPanel` 2 条；`tests/test_contract.py` + `tests/fixtures/api_contract_snapshot.json` 新增路由/失败场景/字段；`tests/fixtures/state_files_snapshot.json` 与 `tests/test_architecture.py` 状态文件/路由计数守卫同步。
- 文档：`docs/API_CONTRACT.md`、`docs/STATE_MIGRATION_MATRIX.md`、`README.md`、`docs/TEST_PLAN.md`（修正 PR-B 遗留 864→实际数并记本轮新增）、`docs/ARCHITECTURE.md`、`docs/INTELLIGENCE_DEFAULTS.md`、本 plan。未改 `pipeline.conf`、`runtime/`、`configs/`、`bin/`、`.env`、`deploy/`、danger/生产/NAS；未 tag/发布。

### 生效一致性、优先级与状态/路由守卫变更

- 生成运行配置时给链上非叶子节点注入 `dialer-proxy: 下一跳`；目标节点的测速、`GROUP_PROBE`、引用该节点的 random/sticky/specify 端口条目全部走同一份生效链；未配置节点保持直连。
- 端口条目 `chain` 模式显式 via 优先于落点节点级链式；显式 via 自身的节点级链式作为尾链；`port_entries` 的 `members`/`via` 语义不变。链式无效时相关条目在 `_entry_plan` 明确跳过（`node_chain_dead`，原因「节点链式不可用」），`GROUP_PROBE` 排除无效目标。
- 测速成功时 `chain.path`/`chain_path` 来自内核 `/proxies` 读回的 `dialer-proxy` 链（`path_source=kernel`）；内核没有 dialer-proxy（`kernel-missing`）、链不一致（`kernel-mismatch`）、读不到 `/proxies`（`kernel-unavailable`）、超时无延迟、中转停用/删除、写盘/reload 失败都明确 `chain_error`/`status=fail` 且不把直连结果当链式成功。
- 路由计数有意更新为 **34 唯一路径 / 35 method+path（13 GET + 22 POST）**；新状态文件 `runtime/node_chains.json` 已进代码常量、迁移矩阵与状态快照守卫。

### 测试与反向验证

- 新增/改写用例：`TestNodeChains` 13 条（保存/修改/清除/重启/多跳/非法/provider/写盘与 reload 回滚、配置生成端口条目与 `GROUP_PROBE` 生效一致性、显式 via 优先级与无效跳过、链式端到端测速与内核路径读回、内核路径缺失/不符/不可用/超时、禁用恢复与删除剪枝、并发 single-flight、status/行字段）；`tests/test_api.py` 2 条；`TestNodeChainPanel` 2 条；契约/架构守卫同步。
- 反向验证（临时改坏 → 对应用例红 → 还原复跑绿）：
  1. 临时去掉 `_apply_node_chains` 的 `proxy["dialer-proxy"] = path[i + 1]` → `test_generation_injects_chain_for_all_entry_modes_and_probe_group` 红（`'b' != None`）；还原后绿。
  2. 临时跳过 `_refresh_delays_impl` 的内核路径校验分支 → `test_kernel_path_missing_or_mismatch_or_unavailable_is_chain_failure` 红（链式失败却回直连 `321`）；还原后绿。

### 门禁（当轮输出）

- `.venv/bin/python tests/run_all.py` → `883/883 passed`，`OK`，0 skip（67.577s；在 PR-B 的 866 基础上新增 17 条）。
- `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`。
- `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。
- 界面回归（L2：节点页新增按钮/链式块/延迟格字段）连跑 3 次全绿：三次均为 `883/883 passed` + `52 pass / 0 warn / 0 fail · 14 项检查域` + `42/42 过 4.5:1`（run_all 分别 67.577s / 67.618s / 66.831s）。

### 产品体验最终检查方式 / 隔离环境入口与端口条目边界（发布单 211 执行）

1. 发布上线后先只读核：`GET /api/v1/nodes?dedupe=0` 行有 `chain/chain_delay_ms/chain_path/path_source/chain_error`（未配置 `chain:null`）；`GET /api/v1/status` 有 `node_chains`；节点页 6 列不变、操作列有「测速」「链式」、链式块可查看/配置/清除并显示状态/失败原因。
2. 隔离同版本可写环境复验（不碰生产）：取本 PR 合并后同版本提交，在 `/tmp` 建独立 worktree/副本（不带生产 `runtime/`、`configs/`、`.env`；软链或拷贝同版本 `bin/mihomo`）；用独立环境 `.env`（`MPOOL_PORT=18006`、`MPOOL_CONTROLLER=127.0.0.1:19095`、`MPOOL_LOCAL_PORT=17893`、`MPOOL_LOCAL_VLESS_PORT=27990`、`MPOOL_CFWS_PORT=18443`、`MPOOL_IPQ_PORT=17894`、`MPOOL_TOKEN=<隔离专用>`、`MPOOL_PORT_RANGE=23000-23999`，`configs/ports.conf` 写 `range = 23000-23999`）启动；导入至少 2 个可测节点 A/B。
3. 体验步骤：节点页给 A 配置链式 via=B → 点「测速」记录链式端到端延迟/路径 `A ← B` 与 `path_source=kernel` → 清除链式再测一次，对比直连与链式延迟；重开面板/重启隔离实例确认 `runtime/node_chains.json` 仍保留、重载后 `runtime/config.yaml` 仍注入 `dialer-proxy`；建引用 A 的 random/sticky/specify 端口条目验证生效一致性；建一条 chain 模式条目（落点 A、显式 via 另一节点）验证显式 via 优先；停用/删除中转或停用目标验证明确原因且不静默直连，恢复后链式恢复。
4. 端口条目边界：节点级链式是节点身份上的持久配置（`runtime/node_chains.json`），端口条目 `chain` 模式仍是条目自己的落点+显式 `via`（`runtime/port_entries.json` 的 `members`/`via` 不变）；两者并存时端口条目显式 `via` 优先于落点节点级链式。隔离环境只用 23000-23999 端口段，不碰生产 22000-22999 / NAS compose/.env/`MPOOL_TAG` / 生产数据；生产只读核对链式字段与旧字段不回归。

### 回滚

- 仓库内纯代码/测试/文档可逆改动，`git revert` 本 PR 提交即可；`runtime/node_chains.json` 为独立可选状态文件，旧版本不读取也不受影响。
- 未涉及状态迁移/危险区/删除数据/生产端口段/NAS/部署件/`MPOOL_TOKEN`/`bin/mihomo`；未 tag/未发布。
