# item 206 追加修复：慢/超时节点出口 IP 探测失败（多端点回退 + 自适应超时 + 预算公平 + 失败原因可见）

> 任务书：`/home/xirizhi/.orca/bots/mihomo-pool/scratch/item206-slow-exitip-spec.md`（必读）。
> 基线：`origin/master` `c0e31da43f03225a78eef0aa00750ad934a03c91`（已 `git fetch origin` 核对）。
> 分支：`fix/item-206-slow-exitip`（从 `origin/master` 切，只推 `origin`，不推 `master` / 不碰 `upstream`）。
> 范围：承接已合入并上线的 PR #136（item 206）；本轮是产品体验 12:21 生产终验未过后的追加修复，不另开 PR 线。

## 加载记录

- `mihomopool-dev` → `pipeline-dev` → `leader` → `neat-freak`

（按实际 `skill` 工具加载顺序；交棒前与回执「已加载」逐项一致。）

## 基线（2026-12-17，动手前实测，分支起点 `c0e31da43f03`）

- 单测：`.venv/bin/python tests/run_all.py` → `919/919 passed`，`OK`，0 skip（72.6s）
- 面板自查：`node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`，OK
- 对比度：`node tools/contrast-check.mjs` → `42/42 过 4.5:1`
- 节点页 smoke：`node tools/panel-nodes-smoke.mjs` → OK，`共 2 行 · 3 个节点`

## 生产实证与根因证据（任务书 + 代码复核）

- 生产 12:19 轮：298 节点、实测有延迟 93 个（`last_delays[node]` 为整数）；`ipq_health.geo.last_run`
  在 12:18:48 为 `status=partial`、`candidates=93`、`probed=32`、`updated=91`、`skipped_budget=0`、
  `reason="有 2 个节点这一轮没探到出口 IP"`。
- 缺 2 个：`TW-Changhua-h-2247111-bcbc`（`delay_ms=1199`、`availability="timeout"`、`geo_source="region:TW"`）
  与 `TW-Taichung-h-249853-biee`（`delay_ms=1219`，其余同样）：二者有整数延迟数值（`<` 测速 1500ms），
  属验收口径的「有延迟节点」；`availability=timeout` 只是 `delay_ms > max_ms(500)`，不得据此排除。
- 代码复核（`mihomo_mgr.py`）：
  - `_exit_ip_via_port(port)` 只建 `{"http": "http://127.0.0.1:<port>", "https": ...}` 代理 opener，
    只请求单一端点 `http://api.ipify.org`，`timeout=8`，只试一次；异常一律 `return None`，无失败原因。
  - `_exit_ip_via_probe(node)` 只把 `HUB-PROBE` 切到该节点后调用 `_exit_ip_via_port(self.ipq_port)`；
    `ControllerError` 也只 `return None`。
  - `_check_ip_quality_impl()` 的 `candidates` 已经按 `isinstance(last_delays.get(n), int)` 选，
    包含慢/超门限节点（这一点保持，并补测试锁定）；探测串行，`deadline = time.time() + IPQ_BUDGET_S`，
    循环只在开头看全局 deadline，单个慢/失败节点最多可吃掉 8s 且没有每节点上限/失败原因。
  - `IPQ_BUDGET_S=45` 是全部 todo 节点共享预算；若简单给每节点多端点重试，慢/失败节点可能挤光预算，
    后面的节点会 `skipped_budget`。
- 验收口径（不缩窄）：`last_delays[node]` 为整数的节点（含 `delay_ms > max_ms` 的慢节点）都是有延迟节点；
  发布上线后生产全部有延迟节点须有实测出口 IP、国家/城市、经纬度（`geo_source=measured`），
  `ipq_health.geo.last_status` 不再因「没探到出口 IP」停在 partial。

## 端点 / 超时 / 每节点上限 / 预算公平设计

- **端点列表（固定常量，不从外部输入拼接）**：`EXIT_IP_ENDPOINTS` 顺序尝试，HTTP 与 HTTPS 混合，
  来自不同服务：
  1. `http://api.ipify.org`
  2. `https://api.ipify.org`
  3. `http://ifconfig.me/ip`
  4. `https://ipinfo.io/ip`
  5. `http://icanhazip.com`
  逐个尝试；单端点抛错/超时/HTTP 错误/被阻断/回执为空/回执不是 IP（HTML 等）就换下一个；
  只有完整 strip 后过 `looks_like_ip()` 的回执才算 IP，不编造、不把错误页当 IP。
- **慢节点自适应超时**：单次尝试超时 `timeout = clamp(8s, 15s, 3 × 已知延迟秒数)`。
  未知延迟或延迟 < 2.67s（含生产 1199/1219ms）取下限 `8s`（不低于现有 8s）；
  延迟 3s → 9s、4s → 12s、≥5s → 上限 15s。已知延迟从 `last_delays[node]` 读；慢节点不因
  `availability=timeout` 被跳过。
- **每节点总尝试上限**：`IPQ_NODE_ATTEMPT_BUDGET_S = 16.5s`（保证两次最短 8s 尝试 + 0.5s 调度余量；
  单端点失败很快时可在上限内走完全部端点）。每次发起尝试前检查节点截止时刻；剩余不足 8s 时不再发起
  新端点（记录最后错误/已尝试端点）。节点截止时刻同时受全局预算截止时刻约束，任何一次 `open`
  的 `timeout` 不低于 8s，且不超过节点/全局剩余预算（余量按其上限截断）。
- **全局预算公平**：
  - 全局 `deadline = start + IPQ_BUDGET_S`（45s，沿用）；每个节点启动前检查全局剩余预算，
    剩余不足 `EXIT_IP_MIN_TIMEOUT_S(8s)` 时不再启动新节点（按 `skipped_budget` 如实计数）。
  - 每个节点最多消耗 `IPQ_NODE_ATTEMPT_BUDGET_S`（16.5s），慢/失败节点不能无限重试吃光 45s；
    其它节点仍能拿到剩余预算（一个 16.5s 的失败节点之后还剩 28.5s，足够继续探后面的节点）。
  - 未启动探测的节点数记 `skipped_budget`；实际启动但没探到 IP 的节点记入
    `ipq_health.geo.node_failures`，二者在回执/健康视图里分字段、文案也分开，不混为「没探到」。
  - 失败节点不写 `node_ip_cache`/`node_quality` 成功缓存，下一轮自动重试；成功节点的 6h
    `NODE_IP_TTL`、48h `IPQ_TTL`、同 IP 复用与 `ip_ts`/`info_ts` 不变语义保持。
  - 锁仍只罩「读状态 / 写结果」，探测在锁外；每轮结果仍写一行 `service.log`，不带 traceback。

## 失败原因口径

- 每个节点探测记录 `tried: [{endpoint, error}]` 与 `reason`（错误类别来自 `ipq_error_reason`：
  `超时` / `HTTP xxx` / `连不上（…）` / `回执不是 IP` / `回执为空`；切换 `HUB-PROBE` 失败另记）。
- 失败节点的原因只读、不编造 IP/坐标，写入 `status.ipq_health` / `/api/v1/nodes` 的
  `ipq_health.geo.node_failures`（进程态，随 `ipq_health` 提供，不改 `runtime/ipq.json` 三键结构）：
  - `node_failures`: `{节点名: {ts, age_s, reason, tried:[{endpoint, error}]}}`；
  - 成功或不再是有延迟节点/已删节点时从表中移除；本轮因预算未轮到的节点不写入失败表
    （保留它们上一次失败原因若仍在候选内，便于面板看到上次原因）；
  - 同 IP 旧情报与旧 `node_quality` 记录口径不变：探测失败不改写旧记录、不把 `ip_ts`/`info_ts`
    写成 now；不存在的旧记录不会被新建。
- 轮级 `geo.last_fail.reason` / `last_run.reason` 分别统计「这一轮没有探到 N 个节点的出口 IP」与
  「另有 M 个节点因时间预算这一轮没轮到」，预算截断与探了没探到不混淆。

## UI 行为（节点页如实显示未定位 + 原因）

- `geoCellHtml(n, IPQ_TTL, d.ipq_health)`：
  - 仍未定位的延迟节点（`delay_ms` 为数值或 `availability=timeout`）位置列可见文字显示「未定位」，
    `title` 写「未定位原因：」+ `ipq_health.geo.node_failures[节点名/别名].reason`（含尝试端点与错误类别）；
    没有逐节点原因时回退到 `ipqRowNote(ipq_health)`；不把 `region:*` 质心/估算坐标显示成实测。
  - 无地理但有出口 IP 的延迟节点：显示「未定位」，title 说明「出口 IP 已测到，但这条 IP 没有地理/经纬度情报」。
  - 非延迟/未测节点保持原来的「—」与旧 title 口径（不破坏 smoke）。
- `ipCellHtml` 空出口 IP 的 title 也优先带该节点失败原因（无则回退 `ipqRowNote`），可见文字仍是「—」。
- 延迟数值与「超时」状态并存：延迟格仍显示 `1199ms`（数字是实测），title 说清「超过门限（本行延迟 Xms）」，
  可用列「超时」badge title 写「延迟 Xms，超过门限 max_ms」（不是「测速超时、没有延迟数据」）。
- 只改 `index.html` 里既有组件/类名，不新增颜色/圆角/字号/emoji/渐变/阴影，遵守 README「面板样式」。

## 接口 / 状态 / 文档变更（只增不改）

- `GET /api/v1/status` 与 `GET /api/v1/nodes` 的 `ipq_health.geo` 新增只读字段 `node_failures`（dict；
  为空时为 `{}`）；其余字段语义不变。`/api/v1/nodes` 行顶层 `ip/country/city/lat/lon/ip_ts/info_ts/geo_source`
  语义不变，不新增节点行字段。
- `runtime/ipq.json` 仍三顶层 `nodes/ips/node_ip`，不新增状态文件/路由；`node_failures` 属于进程态
  `ipq_health`，不改 `STATE_MIGRATION_MATRIX` 的文件结构（仅在文档说明）。
- 同步：`docs/API_CONTRACT.md`、`tests/fixtures/api_contract_snapshot.json`、`tests/test_contract.py`、
  `docs/STATE_MIGRATION_MATRIX.md`（口径说明）、`README.md`、`docs/TEST_PLAN.md`。
- 不 tag、不发布、不改部署命令；不改四源纯度评分口径；不删/弱化现有测试与守卫。

## 影响面清单

- `mihomo_mgr.py`：常量 `EXIT_IP_ENDPOINTS` / `EXIT_IP_MIN_TIMEOUT_S` / `EXIT_IP_MAX_TIMEOUT_S` /
  `EXIT_IP_DELAY_FACTOR` / `IPQ_NODE_ATTEMPT_BUDGET_S`；`_exit_ip_timeout(node)`；`_exit_ip_via_port(port)`
  （多端点回退、自适应超时、每节点/全局预算、失败记录）；`_exit_ip_via_probe(node)`（记录失败上下文，
  保持单参签名兼容既有桩）；`_check_ip_quality_impl()`（候选含慢节点、节点预算/全局公平、
  `node_failures` 汇总、预算与失败分开的 reason、不写失败缓存）；`_geo_health_state()` /
  `_ipq_note_run()` / `ipq_health_view()` 带出 `node_failures`。
- `index.html`：`nodeProbeFailure` / `nodeProbeWhy` 辅助；`geoCellHtml` / `ipCellHtml` 带未定位原因；
  `delayCellHtml` / `availCell` 在延迟数值存在时文案不误导（不改可见列结构/颜色令牌）。
- `tests/test_mgr.py`：`TestSlowExitIpFallback`（多端点回退、非 IP 拒绝、慢节点自适应超时与候选口径、
  全失败不编造/旧记录保留/原因可见/下轮重试、预算公平与 `skipped_budget`/失败区分）。
- `tests/test_panel_js.py`：`NODE_GEO_DRIVER` 增补未定位+逐节点原因、不把 `region:*` 当实测、
  慢节点延迟数值与超时文案；函数清单同步新辅助函数。
- `docs/plan/item206-slow-exitip.md`（本文件）、`README.md`、`docs/API_CONTRACT.md`、`docs/TEST_PLAN.md`、
  `docs/STATE_MIGRATION_MATRIX.md`、`tests/fixtures/api_contract_snapshot.json`、`tests/test_contract.py`。
- 不碰：`runtime/`、`configs/`、`bin/`、`.env`、`deploy/`、`deploy.sh`/`start.sh`/`stop.sh`、生产/NAS/隔离 18077。

## 自主执行依据

- 动作：在本仓库内修改上述代码/测试/文档，使慢/超时节点的出口 IP 探测多端点回退、自适应超时、
  预算公平、失败原因可见，并补能红的负例测试与面板未定位展示。
- 可写路径：本 checkout（`/home/xirizhi/Projects/mihomo-pool`）内 `mihomo_mgr.py`、`index.html`、
  `tests/`、`docs/`、`README.md`（不写 `runtime/`/`configs/`/`bin/`/`.env`/`deploy/`）。
- 依据：project-owner §7 项目内可逆自主 + 主人 2026-12-17 明确要求「有延迟节点必须有出口 IP、
  国家/城市、经纬度，不得缩窄到只验收门限内节点」；本轮任务书给出可验收口径与边界。
- 基线 SHA：`c0e31da43f03225a78eef0aa00750ad934a03c91`；可逆性：是（纯仓库代码/测试/文档，
  `git revert` 可回滚，状态文件格式不变）；时间：2026-12-17。
- 不做需征求决定的事（无删数据/停服/花钱/对外发消息/改产品方向/新建或轮换密钥/修改权限/往别人仓库提 PR）。

## 负例红绿证据与复验步骤

- 先补测试，再跑针对性用例确认在旧实现上红（记录命令/输出）；随后实现到绿。
- 反向验证：把实现退回单端点/固定 8s 超时（删掉 `EXIT_IP_ENDPOINTS` 回退/自适应超时）后，
  新增回退/慢节点用例必红；恢复后全绿，记录命令与输出。
- 开发自测：三条门禁现跑全绿 0 skip（用例数/检查项/对比度组数以当轮输出为准）；
  `node tools/panel-nodes-smoke.mjs` 跑通；界面回归连跑 ≥3 次（L2：节点页新增未定位原因/字段）。

### 发布后产品体验复验步骤（由合并后发布单 211 / 隔离 18077 执行）

1. 发布上线后只读 `GET /api/v1/status`：`panel_version.commit` 为本次发布提交；`ipq_health.geo.last_status`
   不再是因「没探到出口 IP」停在 partial，`last_fail.reason` / `node_failures` 可见（若仍有失败节点，
   逐节点有尝试端点与错误类别）。
2. 只读 `GET /api/v1/nodes?dedupe=0`：所有 `delay_ms` 为整数的节点（含 `delay_ms > max_ms`、
   `availability="timeout"` 的 1199/1219ms 节点）都有顶层 `ip/country/city/lat/lon/ip_ts/info_ts`
   且 `geo_source="measured"`；不再有「有延迟但 IP/地理为空」的行。
3. 面板节点页：原先 2 个慢节点显示出口 IP、国家·城市、经纬度；若某节点仍失败，位置列可见「未定位」
   且 title 给出尝试端点/失败原因；不把 `region:*` 估算显示为实测；延迟格显示 1199/1219ms 且
   「超时」badge title 说明是超过门限（不是没测到）。
4. 概览 3D 地球仪：已定位计数与节点行一致，估算/未定位分开，不混算实测；只看不改生产配置。

## todo

- [x] 1. 写 plan（本文件）与加载记录；记录基线门禁数字。
- [x] 2. 先写能红的负例测试（多端点回退/非 IP 拒绝、慢节点自适应超时与候选、全失败不编造与原因可见、预算公平与 skipped_budget 区分、面板未定位原因）。
- [x] 3. 后端实现：固定多端点 + 非 IP 校验回退、自适应超时、每节点上限、全局预算公平、失败原因 node_failures、不改缓存/TTL/旧记录口径。
- [x] 4. 面板实现：节点页未定位+逐节点原因、不把估算当实测、慢节点延迟/超时文案不误导；样式守规。
- [x] 5. API/状态/文档/快照/契约同步（API_CONTRACT、snapshot、test_contract、README、TEST_PLAN、STATE_MIGRATION_MATRIX）。
- [x] 6. 反向验证（退回单端点/固定超时新用例必红，恢复全绿）；记录命令与输出。
- [x] 7. 三条门禁现跑全绿 0 skip + panel smoke，界面回归连跑 ≥3 次；更新 plan 结果。
- [x] 8. 交棒前加载 `neat-freak` 清场，核对 plan「加载记录」与回执「已加载」一致；提交推 `origin` 工作分支，附 `mihomopool.check` 事件回执。

## 验证结果（2026-12-17，分支 `fix/item-206-slow-exitip`，基线 `c0e31da`）

### 负例红绿证据

- 先写测试在后端/面板实现之前跑：
  - `.venv/bin/python -m unittest tests.test_mgr.TestSlowExitIpFallback -v`
    → `Ran 6 tests ... FAILED (failures=3, errors=3)`：多端点回退返回 `None`、自适应超时
    `[8.0, 8.0] != [8.0, 12.0]`、预算用例 `probed 0 != 3`、`EXIT_IP_ENDPOINTS`/`node_failures`
    尚不存在。
  - `.venv/bin/python -m unittest tests.test_panel_js.TestNodeGeoPanel -v`
    → `FAIL`（`index.html` 里找不到 `nodeProbeFailure`/`nodeProbeWhy` 与未定位逐节点原因）。
- 实现后：
  - `.venv/bin/python -m unittest tests.test_mgr.TestSlowExitIpFallback -v` → `Ran 6 tests ... OK`
  - `.venv/bin/python -m unittest tests.test_panel_js.TestNodeGeoPanel -v` → `Ran 2 tests ... OK`
- 反向验证：备份 `mihomo_mgr.py` 后临时把 `EXIT_IP_ENDPOINTS` 退回仅 `http://api.ipify.org`、
  `_exit_ip_timeout` 退回固定 8s，跑回退/非 IP/慢节点超时三条新用例 →
  `FAILED (failures=2, errors=1)`（`'203.0.113.7' != None`；`[8.0, 12.0] != [8.0, 8.0]`；
  HTML 回退用例因单端点索引越界 `IndexError`）；从备份恢复后 `sha256sum` 与备份一致，
  6 条新用例重新 `OK`。

### 门禁与界面回归（最终提交前现跑）

- `.venv/bin/python tests/run_all.py` → `Ran 926 tests ... OK`，`926/926 passed`，0 skip（73.1s）；
  基线 919 + 新增 `TestSlowExitIpFallback` 6 条 + `test_contract` 1 条 = 926。
- `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`，`ui-audit: OK`。
- `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。
- `node tools/panel-nodes-smoke.mjs` → `panel-nodes-smoke: OK`（`共 2 行 · 3 个节点`）。
- 界面回归连跑 3 次全绿：`tests.test_panel_js`（112 条）连续 3 次 `OK`；
  `panel-nodes-smoke.mjs` + `TestNodeGeoPanel`/`TestIpqExportStates` 连续 3 次 OK。

### 改动文件（影响面最终清单）

- `mihomo_mgr.py`：多端点常量/回退、`_exit_ip_timeout`、每节点/全局预算、逐节点失败
  `node_failures`、`ipq_health_view` 透出、预算/失败分述的 reason（不改 `ipq.json` 三键、
  TTL/复用/旧记录口径与四源纯度评分）。
- `index.html`：`nodeProbeFailure`/`nodeProbeWhy`、`geoCellHtml`/`ipCellHtml` 未定位与逐节点原因、
  `delayCellHtml`/`availCell` 延迟数值与超时文案（无新颜色/圆角/字号/阴影/emoji）。
- 测试：`tests/test_mgr.py`（+6）、`tests/test_panel_js.py`（NODE_GEO_DRIVER 断言与函数清单）、
  `tests/test_contract.py`（+1）、`tests/test_api.py`（假池 geo 补 `node_failures`）、
  `tests/fixtures/api_contract_snapshot.json`（`geo.node_failures` 形状）。
- 文档：`docs/plan/item206-slow-exitip.md`、`README.md`、`docs/API_CONTRACT.md`、
  `docs/STATE_MIGRATION_MATRIX.md`、`docs/TEST_PLAN.md`。
- 未碰：`runtime/`、`configs/`、`bin/`、`.env`、`deploy/`、`deploy.sh`/`start.sh`/`stop.sh`、
  生产/NAS/隔离 18077；未 tag/发布/改部署命令/改四源纯度评分/删弱既有测试与守卫。

### 遗留 / 未验项

- 无 `pending`；生产发布后的终验（见「发布后产品体验复验步骤」）不在本开发轮范围，
  由合并后发布单 211 与隔离 18077 / 生产只读核对执行，不能把本开发自测说成生产已通过。
