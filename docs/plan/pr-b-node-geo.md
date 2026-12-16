# PR-B 节点地理（item 206）：有延迟节点出口 IP / 地理 / 经纬度 + 按 IP 缓存

> 分支 `fix/pr-b-node-geo`，从 `master` / `origin/master` `d6cd5cd990a11f86cdc2a612cd24872f185516a4` 切出。只推 `origin`（`guicaiyue/mihomo-pool`），不碰 `upstream`、不推 `master`。
> PR：<https://github.com/guicaiyue/mihomo-pool/pull/136>（base `master`，实现提交 `dadfe25`）。
> 任务书：`/home/xirizhi/.orca/bots/mihomo-pool/scratch/pr-b-spec.md`；item 206，RUN `84e21f40-ffa7-4df8-9147-70a9b284a4c0`，关键交接键 `mihomo-pool:item-206:d6cd5cd:fix-merged`。本轮只做 PR-B（item 206），不碰 207/209，不 tag、不发布。

## 加载记录

- `mihomopool-dev` → `pipeline-dev` → `leader` → `neat-freak`

（按实际 `skill` 工具加载顺序；交棒前与回执「已加载」逐项一致。）

## 基线（动手前实测，2026-12-17）

- 分支起点：`master` = `origin/master` `d6cd5cd990a11f86cdc2a612cd24872f185516a4`。
- 门禁现跑：
  - `.venv/bin/python tests/run_all.py` → `854/854 passed`，`OK`，0 skip（66.3s）；
  - `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`；
  - `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。
- 现状（按代码实际，不照抄任务书）：
  - 生产 `runtime/settings.json`：`ipq_enabled=0`、`auto_test_s=1800`；`runtime/ipq.json` 的 `nodes` 里旧记录有 `country/city/ip`，绝大多数 `lat/lon=null`。
  - `Pool._check_ip_quality()` 开头 `if not ipq_enabled: return skip`，整条出口 IP + 地理 + 纯度路径都挂在纯度开关上；`refresh_delays()` 只在 `ipq_enabled=1` 时调用它。
  - `node_quality` 的记录由 `_check_ip_quality` 写，`ipq.json` 三键 `nodes/ips/node_ip`；`node_geo()` 读 `node_quality` 的 `lat/lon`（实测优先，否则名字里地区码质心 `region:XX`）。
  - `/api/v1/nodes` 行已有 `geo/geo_source/quality/ip/country/city/ip_age_s/quality_age_s`，尚无顶层 `lat/lon/ip_ts/info_ts`；`index.html` 的 `geoCoords(n)` 读 `quality.lat/lon`；`globe.js` 用 `n.geo`，并把地区质心也计入「已定位」。
  - `ipq_health` 只有纯度视角（`enabled=ipq_enabled`）；面板把它当成「出口 IP / 地理位置也关了」。

## 方案选择与开关语义 / 自主执行依据

**选方案 a：把节点出口 IP / 地理分析从纯度开关 `ipq_enabled` 解耦，独立子路径始终开启。**

- 节点出口 IP、国家/城市、经纬度分析不再受 `ipq_enabled` 控制：有整数延迟的节点每轮测速（自动/手动）、启动/重载后的后台首轮都会走这条路径，产物继续落 `runtime/ipq.json`（复用 `nodes/ips/node_ip` 三键，不新增状态文件）。
- `ipq_enabled` **只**控制四源纯度评分（ip-api + ipapi.is + proxycheck + StopForumSpam 计算 `score`/`kind`/`sources`）：关闭时只查 ip-api 批量取出口 IP 与地理，不调用另外三个源、不写/改纯度分；`ipq_score()`、权重、源集合、评分行为一字不改。
- 不新增设置键（`DEFAULT_SETTINGS` 仍 11 键，避免设置契约/迁移/快照扩散）；独立子路径即「始终开启的地理路径」。
- 启动/重载触发：`reload()` 成功后置 `_geo_pending=True`，自动测速后台线程（`reload()` 已 `_ensure_autotest()`）在 1s 内看到标记就先跑一次地理检查（对盘上 `last_delays.json` 里已有延迟节点），之后恢复原有周期；手动/自动测速 `refresh_delays()` 结束后始终调用 `check_ip_quality()`。无需人工点按钮；生产 `auto_test_s=1800` 也覆盖。
- 自主执行依据：主人 2026-12-17 明确要求「有延迟节点必须有出口 IP/地理位置/经纬度、3D 球要能渲染、位置必须知道」，并授权本批项目内可逆自主（项目仅改本仓库代码/测试/文档，动作可逆，基线 SHA `d6cd5cd`，时间 2026-12-17）；方案 a 不改四源纯度评分口径、不新增/轮换密钥、不碰 danger/生产/NAS/部署件。

## 缓存 / 时刻 / 失败口径

- 节点→出口 IP 缓存 `NODE_IP_TTL=6h`（`node_ip[node]={ip, ts}`），过期才重探；同一出口 IP 的节点共用 `ips[ip]` 一份 IP 情报（按去重 IP 批量查询 ip-api，一次外部请求覆盖多个节点/同 IP 多节点）。
- IP 情报缓存 `IPQ_TTL=48h`：`ips[ip].ts` 为四源完整情报时刻；新增 `ips[ip].geo_ts` 记录纯地理情报（ip-api）时刻；地理新鲜度优先 `geo_ts` 再回退 `ts`（兼容旧 `ipq.json` 记录无 `geo_ts`）。纯度新鲜度仍只看 `ts`（`_qscore` 不变）。
- 节点记录保留 `ts`（这一轮刷新时刻）、`ip_ts`（该节点出口 IP 测量时刻）、`info_ts`（该 IP 情报查询时刻）；复用缓存不把 `ip_ts`/`info_ts` 改成 now。
- 失败/超时/预算截断/上限截断/零结果：不编造 IP/经纬度（不写 0/0、不拿地区质心冒充实测）；保留该节点旧记录（旧 `ts/ip_ts/info_ts` 原样），如果旧记录存在；失败原因/截断数/未定位原因写进 `ipq_health`（新增 `geo` 子块 + 顶层最近运行摘要，`enabled` 仍表示纯度开关，另加 `geo_enabled:true`）。面板行内说明改读地理健康状态，不再把 `ipq_enabled=0` 说成出口 IP/地理位置不会更新。
- 只分析 `node_list` 中 `last_delays[node]` 为整数的节点；无延迟/超时节点不发探测；已删节点（不在 `node_list`）从 `node_quality` / `node_ip` 清理，不发请求。

## 接口 / 状态（只增不改）

- `GET /api/v1/nodes` 行新增顶层 `lat` / `lon`（仅实测数值，缺则 `null`；不拿质心/0 填）、`ip_ts` / `info_ts`（数值或 `null`）；保留 `geo/geo_source/quality/ip/country/city/ip_age_s/quality_age_s` 原语义；合并行同步带 `geo/geo_source/path/lat/lon/ip_ts/info_ts`。
- `GET /api/v1/status` 的 `ipq_health` 保留旧字段（`enabled` 仍 = `ipq_enabled`，其余纯度/源/截断字段语义不变），新增 `geo_enabled: true` 与 `geo{enabled,last_run_ts,last_run_age_s,last_ok_ts,last_ok_age_s,failures,last_fail,last_status,last_run,last_skip,has_data,records,skipped_budget,skipped_cap,ttl_s}`；地理路径运行也更新顶层最近运行摘要（失败原因/截断/状态可见）。
- `runtime/ipq.json` 仍三顶层 `nodes/ips/node_ip`，旧格式（无 `geo_ts`、无 `score_parts/sources`）可读可继续用；不新增状态文件。
- 同步 `docs/API_CONTRACT.md`、`tests/fixtures/api_contract_snapshot.json`、`tests/test_contract.py`、`docs/STATE_MIGRATION_MATRIX.md`（仅口径说明，无新文件名）、`docs/INTELLIGENCE_DEFAULTS.md`、`README.md`、`docs/TEST_PLAN.md`；`tests/test_architecture.py` 路由 33/34 与状态文件守卫保持绿。

## 3D 地球仪 / 节点页

- 3D 球优先用实测坐标（顶层 `lat/lon` 或 `geo_source=measured` 的 `geo`）；无实测才用地区质心（`geo_source=region:*`）并标「估算」；缺坐标标「未定位」。`已定位/未定位` 数字与实际一致，估算数量单独显示，不把质心算成实测。
- 节点页 `geoCoords` 优先读顶层 `lat/lon`（缺则回退 `quality.lat/lon` 兼容旧服务端），缺任一/非有限数即 `null`，不编造；继续显示国家·城市 + 经纬度、title 带出口 IP/经纬度/情报年龄；空值说明改按地理健康状态。

## 测试与反向验证

- 新增 `tests/test_mgr.py`：`ipq_enabled=0` 仍探测出口 IP、写 `ip/country/city/lat/lon` 到 `ipq.json` 与 `/api/v1/nodes` 并重启保留；同 IP 多节点只外呼一次、缓存命中不重复外呼（计次）；`ip_ts/info_ts` 复用不改写成 now；源失败/超时/批返回空、预算/上限截断不编造、保留旧情报、健康视图可见失败/截断；无延迟节点不探测；已删节点不请求且清理旧记录；旧 `ipq.json` 格式兼容；纯度开关开启时四源评分口径不变（回归既有用例）。
- 新增/更新 `tests/test_panel_js.py`：`geoCoords` 读顶层 `lat/lon`、缺字段不编造；地理/纯度解耦后 `ipq_health` 文案（纯度关、地理仍工作；地理失败原因）；globe 坐标/估算/未定位计数（纯函数/静态解析 + `tools/globe-smoke.cjs` 保持）。
- 反向验证至少一处：删掉 `lat/lon` 返回或改坏缓存 TTL 判定，对应用例能红，然后还原复跑绿。
- 门禁三条现跑全绿 0 skip。

## 产品体验最终检查方式与安全入口

- 发布阶段（走发布单 211）上线后：只读核 `GET /api/v1/nodes?dedupe=0` 有延迟节点带 `ip/country/city/lat/lon` 与 `geo_source`，`GET /api/v1/status` 的 `ipq_health.geo` 显示运行成功/失败原因；概览 3D 地球仪节点落在实测坐标，「已定位/未定位/估算」与节点数一致；节点页每行显示出口 IP、国家·城市、经纬度，未定位行有原因。
- 隔离同版本核 3D 球渲染与无定位提示（浏览器冒烟/模拟接口，不碰生产）：`tools/globe-smoke.cjs` 需 Chrome。
- 安全入口：只读接口/只读页面；不点重启、不改生产配置；若需验证写盘/重启保留，先看 `runtime/ipq.json` 写入记录与重启后的 `ip_ts/info_ts` 不变。

## 回滚

- 纯仓库内代码/测试/文档可逆改动：`git revert` 本 PR 提交即可；不涉及状态迁移/新状态文件/危险区/生产配置。回滚后旧版仍能读同一份 `ipq.json`（三顶层格式不变）。

## todo

- [x] 1. 写 plan（本文件）与加载记录；记录基线门禁数字。
- [x] 2. 后端解耦：`check_ip_quality()` 始终跑出口 IP/地理路径，`ipq_enabled` 只管纯度四源；缓存/TTL/时刻/失败保留/已删节点清理/健康 `geo` 子视图。
- [x] 3. 触发路径：`refresh_delays()` 始终触发、`reload()` 置后台待办由自动测速线程触发；启动/重载覆盖已有延迟节点。
- [x] 4. `/api/v1/nodes` 行加顶层 `lat/lon/ip_ts/info_ts`（含合并行），面板 `geoCoords/ipqHealthText/ipqRowNote` 适配解耦与顶层字段；globe 用实测坐标并标估算/未定位。
- [x] 5. 先红后绿补测试：持久化重启、缓存计次、同 IP 复用、时刻不变、失败/超时/预算/上限/零结果不编造与健康可见、无延迟不分析、已删不残留、旧格式兼容、`ipq_enabled=0` 地理工作、globe/节点页坐标；反向验证并记录。
- [x] 6. 同步契约/快照/文档（API_CONTRACT、api_contract_snapshot、test_contract、STATE_MIGRATION_MATRIX、INTELLIGENCE_DEFAULTS、README、TEST_PLAN、ARCHITECTURE 如必要）。
- [x] 7. 门禁三条现跑全绿 0 skip，界面回归连跑 ≥3 次（L2：新增字段/位置/globe）；更新 plan 结果与数字。
- [x] 8. 加载 `neat-freak` 清场、核对「加载记录」/回执一致；提交推 `origin` 工作分支，附 `mihomopool.check` 事件回执（branch/head sha/plan）。

## 结果（2026-12-17）

### 改动摘要

- `mihomo_mgr.py`：`check_ip_quality()` 外层兜底不变，内部实现拆成始终运行的出口 IP / 地理路径与受 `ipq_enabled` 控制的四源纯度评分；新增 `ipq_geo_complete()` / `ipq_info_geo_ts()` / `_num_or_none()`；`ipq.json` 沿用 `nodes/ips/node_ip` 三键（地理专用查询记 `ips[ip].geo_ts`，不刷新旧纯度 `ts`）；失败/预算/上限/零结果保留同 IP 旧记录并写入 `ipq_health.geo` 与最近运行摘要；已删节点从 `node_quality`/`node_ip` 清理、无延迟节点不探测；`refresh_delays()` 始终触发地理分析；`reload()` 置 `_geo_pending`，自动测速线程下一拍先跑一次地理分析；`nodes_view()`/合并行顶层带出 `lat/lon/ip_ts/info_ts`（合并行同时补 `geo/geo_source/path`）。
- `index.html`：`geoCoords()` 优先顶层 `lat/lon`、缺则回退 `quality.lat/lon`；`geoCellHtml()` 未定位给原因；`ipqExportState/ipqRowNote/ipqHealthText/dedupeNoteText` 在 `geo_enabled=true` 时按 `ipq_health.geo` 说话（纯度关闭只关四源评分，地理仍更新；地理失败/截断/没跑原因可见）；老服务端无 `geo_enabled` 维持旧话术。
- `static/globe.js`：`positionOf()` 优先顶层实测 `lat/lon` 或 `geo_source=measured`，无实测才回退地区质心并标「估算」，缺坐标「未定位」；count 同时列实测/按地区估算/未定位，不把质心当实测。
- `tests/test_mgr.py`：新增 `TestNodeGeoDecoupled` 8 条；更新 `TestIpqHealth.test_disabled_is_off_not_missing` / `test_refresh_delays_keeps_the_ipq_receipt_without_polluting_delays` 为解耦后口径（断言只增/强化）。
- `tests/test_panel_js.py`：新增 `TestNodeGeoPanel` 2 条（真跑面板函数 + globe 实测/估算/未定位接线）。
- `tests/test_contract.py`、`tests/test_api.py`、`tests/fixtures/api_contract_snapshot.json`：同步 `/api/v1/nodes` 顶层 `lat/lon/ip_ts/info_ts` 与 `ipq_health.geo_enabled/ip_ttl_s/geo`（只加不删）。
- 文档：`docs/API_CONTRACT.md`、`docs/STATE_MIGRATION_MATRIX.md`、`docs/INTELLIGENCE_DEFAULTS.md`、`README.md`、`docs/TEST_PLAN.md`、本 plan。未改 `pipeline.conf`、`runtime/`、`configs/`、`bin/`、`.env`、`deploy/`、danger/生产/NAS；未 tag/发布；未新增状态文件/路由（仍 33 路径 / 34 method+path）。

### 反向验证（临时改坏 → 对应用例红 → 还原复跑绿）

- 把 `nodes_view()` 顶层 `"lat": lat` 改成 `None` → `TestNodeGeoDecoupled.test_geo_runs_with_purity_off_persists_and_serves_nodes` 红（`rows["n1"]["lat"]` 为 None）；还原后绿。
- 把 IP 情报 48h 缓存判定 `now - geo_stamp > IPQ_TTL` 改成 `* 1000` → `TestNodeGeoDecoupled.test_same_ip_reuses_one_query_and_keeps_each_timestamp` 红（过期后未重查，calls=1≠2）；还原后绿。

### 门禁（当轮输出）

- `.venv/bin/python tests/run_all.py` → `864/864 passed`，`OK`，0 skip（66.821s；新增 10 条：8 mgr + 2 panel）。
- `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`。
- `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。
- 界面回归（L2：新增字段/位置/globe）连跑 3 次全绿（三次均为 864/864 passed + `52 pass / 0 warn / 0 fail · 14 项检查域` + `42/42 过 4.5:1`；run_all 分别 66.831s / 66.495s / 66.852s）。

### 上线与产品体验最终检查（发布单 211 执行）

1. 发布阶段打 v* tag 上线后，先只读核 `GET /api/v1/nodes?dedupe=0`：有延迟节点带真实 `ip/country/city/lat/lon`（`lat/lon` 非 null）与 `geo_source`；节点页每行显示出口 IP、国家·城市、经纬度，缺坐标行标「未定位」与原因。
2. 只读核 `GET /api/v1/status` 的 `ipq_health`：`geo_enabled:true`，`geo.last_status` / `geo.last_fail` / `skipped_budget` / `skipped_cap` 反映实际；确认生产 `ipq_enabled=0` 下地理仍工作、且未调用 ipapi.is/proxycheck/StopForumSpam（`sources.ipapi.is.asked=0` 等，ip-api 有求值）。
3. 概览 3D 地球仪：有实测坐标的节点落在实测位置，「已定位/未定位」与列表一致，估算节点标「估算」单列，不把质心当实测。
4. 隔离同版本/浏览器冒烟核 3D 球渲染与无定位提示（`node tools/globe-smoke.cjs` 需 Chrome + playwright-core，或隔离实例模拟接口）。
5. 安全入口：上述均为只读接口/页面；不点重启、不改生产配置。若需验证重启保留，先只读看 `runtime/ipq.json` 三键与 `node_ip` 写入，重启后再核 `ip_ts/info_ts` 未被改写。

### 回滚

- 仓库内纯代码/测试/文档改动，`git revert` 本 PR 提交即可；`runtime/ipq.json` 仍三顶层结构，旧版本可直接读回；不涉及状态迁移、新状态文件、危险区/生产配置。

## 退回修复（检查第 2 问，2026-12-17 run 7389）

### 问题与修复

- **问题 1（旧纯度新鲜度被地理刷新改新鲜）**：`mihomo_mgr.py` 纯度关闭分支把节点记录的 `info_ts` 写成 `ipq_info_geo_ts(geo_info)`（即 `geo_ts=now`）；`_qscore` 用 `info_ts`（旧记录缺字段退回 `ts`）判过期，于是 3 天前 95 分的过期记录会被地理刷新救活成 95（原来 60）。修复：地理刷新只更新位置；若同 IP 的旧记录带纯度分，`info_ts` 保留旧值（旧格式没有 `info_ts` 的按原 `ts` 语义保留），`_qscore` 结果不变；无纯度分的纯地理记录仍记 `geo_ts` 作为 `info_ts`。
- **问题 2（纯度关闭时地理运行写顶层纯度账本）**：`_ipq_note_run()` 无条件更新顶层 `last_ok_ts` / `failures` / `last_run` / `last_fail` / `last_status` / `sources` / `last_skip`；`_ipq_note_skip()` 也无条件写顶层 `last_skip`，违背 `ipq_enabled=0` 不改纯度分/账本。修复：仅 `purity_enabled` 为真时更新顶层纯度账本；纯度关闭时所有运行（ok/partial/fail/skip）只写 `ipq_health.geo` 子帐本。内部错误日志的连续失败数按对应账本取。

### 新增用例与反向验证

- `tests/test_mgr.py` `TestNodeGeoDecoupled.test_geo_refresh_keeps_old_purity_freshness`：3 天前 95 分（带 `info_ts` 与旧格式仅 `ts`）地理刷新后 `_qscore` 仍为 60、`info_ts` 不变、位置更新；48h 内新鲜的 95 分仍为 95 且 `info_ts` 不变。
- `tests/test_mgr.py` `TestNodeGeoDecoupled.test_geo_refresh_does_not_touch_purity_health_ledger`：纯度关闭下地理成功/失败/skip 都不改顶层纯度账本字段，只写 `geo` 账本（成功清 `geo.failures`、失败累加 `geo.failures`、skip 记 `geo.last_skip`）。
- 反向验证：把 `info_ts` 改回 `ipq_info_geo_ts(geo_info)` → `test_geo_refresh_keeps_old_purity_freshness` 红；把 `_ipq_note_run` 纯度守卫去掉 → `test_geo_refresh_does_not_touch_purity_health_ledger` 红；还原后两条均绿。
- 文档同步：`README.md`、`docs/API_CONTRACT.md` 说明纯度关闭时顶层纯度账本不动、旧纯度 `info_ts` 不被地理刷新改写。

### 门禁（2026-12-17 当轮现跑）

- `.venv/bin/python tests/run_all.py` → `866/866 passed`，`OK`，0 skip（66.118s；在 864 基础上新增 2 条）。
- `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`。
- `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。

### 改动范围

- 只改 `mihomo_mgr.py`、`tests/test_mgr.py`、`README.md`、`docs/API_CONTRACT.md`、本 plan；未动 `runtime/`、`configs/`、`bin/`、`.env`、`pipeline.conf`、危险区/生产，不 tag/不发布。
