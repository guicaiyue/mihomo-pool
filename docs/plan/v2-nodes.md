# v2 节点页（item 23）：出口 IP、按 IP 去重、关键词/可用列

> 分支 `v2/nodes`（从 master 7b7c4ad 切出）。只推 origin，不碰 upstream、不推 master。
> 设计依据 `docs/v2-redesign.md` §1/§6；探测本身已有，不改四源逻辑，只把 `node_quality`
> 里已有的字段露到 `nodes_view()` 与面板上。

## 基线（动手前实测，2026-12-11）

- 门禁：`157/157 passed`；ui-audit `52 pass / 0 warn / 0 fail · 14 项检查域`；contrast `42/42 过 4.5:1`。
- 运行态（面板 8006）：301 节点；`/api/v1/nodes` 现在返回 301 行，其中 73 行有出口 IP，
  71 个不同 IP，最大别名数 2；按 IP 去重后应为 299 行。
- 现有同 IP 组（用于交付验收）：
  - `84.17.47.147` → `NL-Amsterdam-174714-xrpp`、`NL-Amsterdam-174714-xsxm`
  - `138.199.35.217` → `US-Los Angeles-81993521-kxru`、`US-Los Angeles-81993521-xkau`
- 现状缺陷：`nodes_view()` 每行只有 `quality` 整块，面板拿不到 IP/地理/标签；同 IP 各占一行；
  列头「门限」实际是 `keywords_match`，与 `max_ms` 无关，超时节点也会显示「命中」。

## 方案

### 1) `nodes_view(keywords="", dedupe=True)` 每行字段

保留 `name/type/delay_ms/tested/quality/disabled/source/match`（`match` 仍叫 `match`，兼容 API），新增：

| 字段 | 取值 |
|---|---|
| `ip` / `country` / `city` / `isp` / `as` | 来自 `node_quality[name]`，没有就空串 |
| `tags` | `quality_tags()`：`hosting=true` → `hosting`，否则 `residential`；`mobile` 有标记 → `mobile`；`proxy` → `proxy`；`pc_type=tor` → `tor`；无 quality 为 `[]` |
| `available` / `availability` | 可用判据唯一：未禁用、`delay_ms` 是整数且 ≤ `settings.max_ms`。状态 `ok/timeout/untested/disabled`（超时与超过门限都记 `timeout`，面板都显示「超时」） |
| `names` / `aliases` | 去重后该行包含的全部真实节点名；未合并时 `[name]` / `1` |
| `sources` | 该行包含的真实节点来源名去重；`source` 保留代表节点的来源 |

### 2) 按出口 IP 去重（默认开）

- 只有 `ip` 非空的行走同一 `ip` 分组；**没有 IP 的行各自保留**，不因「都没 IP」被并成一行。
- 合并行：`names` 按延迟升序、同延迟按名字排；`name` 取第一个；`delay_ms` 取组内最优；
  `tested` 取组内任一；`disabled` 仅当组内全部禁用；地理/标签取代表节点（同 IP 必然相同）；
  `match` 取组内任一命中；`available` 优先组内任一可用，否则按 disabled/timeout/untested 收敛。
- `dedupe=False` 返回逐节点视图，每行 `aliases=1`。
- 默认排序（两种视图一致）：可用优先 → 纯度（quality.score）降序 → 延迟升序 → 名字。
  面板默认不再自己重排，直接吃服务端顺序。

### 3) API 与面板

- `GET /api/v1/nodes?dedupe=1|0`：缺省 1；`0/false/off/no` 为关。响应形状不变。
- 节点页表格列：节点 / 类型 / 延迟 / 出口 IP / 地理位置 / 标签 / 纯度 / 关键词 / 可用 / 动作。
  合计 11 列（含勾选），窄屏允许 `.tbl` 内部横向滚动，动作列保持 `nowrap` 不裁切。
- 「按出口 IP 合并」复选框默认勾选；关掉走 `dedupe=0`。
- 合并行显示「别名 N」，悬停 title 看全名，点开在下方展开完整名单。
- **勾选、批量禁用/启用、导出都存真实节点名**：合并行的勾选框对应组内全部 `names`；
  行内启停对组内全部真实节点发一次 `/api/v1/nodes/bulk`（只 reload 一次）。
- 关键词列单独显示命中/—；可用列显示 可用/超时/未测/已停用。面板不再出现「门限」列。
- 端口条目页的成员选择器改走 `dedupe=0`，否则会拿到合并行代表名、丢掉别名。

## todo

- [x] 1. 先写红用例：同 IP 合并（aliases=2、name 取最快）、无 IP 不合并、tags 互斥、
      可用判据（超时/已禁用/慢/可用）、关键词与可用互不影响、默认排序、`match` 字段保留。
- [x] 2. 实现 `quality_tags()` + `nodes_view()` 扩展、去重分组与默认排序。
- [x] 3. `GET /api/v1/nodes` 解析 `dedupe`（缺省 1），API 测试断言转发；FakePool 签名同步。
- [x] 4. 面板节点页：列、合并开关、别名展开、真实节点名勾选与批量启停、关键词/可用渲染；
      端口条目成员选择器 `dedupe=0`。
- [x] 5. 样式只用令牌：别名展开行、地理/IP 列宽与省略；跑 ui-audit + contrast。
- [x] 6. 门禁三条全绿；界面回归连跑 ≥3 次（本轮改的是加列/加开关，按 L2）。
- [x] 7. 线上面板实测：`dedupe=1` 与 `dedupe=0` 行数、最大别名数，同 IP 组点数据；
      列头断言证据（门限列不存在，关键词/可用都在）。
- [x] 8. neat-freak 收尾：README/design 进度与代码对齐，工作区清场，提交推 origin，交检查。

## 验收判据

- `.venv/bin/python tests/run_all.py && node tools/ui-audit.mjs && node tools/contrast-check.mjs` 全 exit 0；
  用例数/检查项/对比度组数以当轮输出为准。
- 线上 `dedupe=1` 行数 = `dedupe=0` 行数 − 有 IP 行数 + 不同 IP 数；同 IP 组两个真实节点名合一行。
- 面板源码里节点表头含「关键词」「可用」，不含「门限」；合并开关默认勾选。

## 结果（2026-12-11）

- 门禁（原命令 `&&` 串起来跑）：`168/168 passed`；ui-audit `52 pass / 0 warn / 0 fail · 14 项检查域`；
  contrast `42/42 过 4.5:1`；整条 `GATE_EXIT:0`。界面回归连同 smoke 连跑 3 次全绿。
- 新增用例 11 条（157 → 168）；老用例的断言没删，只同步了 API FakePool 的 `nodes_view` 签名。
- 线上面板（8006，提交 `ef264d5` 重启后）。出口 IP 探测在后台持续刷新，只有探到 IP 的行才参与合并，
  行数会随探测进度变化；判据用恒等式核对：`dedupe=1 行数 = dedupe=0 行数 − 有 IP 行数 + 不同 IP 数`。
  - 20:12 测量：`dedupe=0` 301 行 / 301 个唯一节点名；`dedupe=1` 294 行，最大别名 2，7 个合并组、
    合并掉 7 行；默认（不带参数）与 dedupe=1 一致。可用 2 行：`HK-Central-h-92361799-xueu` 234ms/纯度 100、
    `HK-Hong Kong-761862-xuam` 335ms/纯度 48。
  - 同 IP 组示例：`139.59.87.113` → `IN-Bengaluru-9598711-xgxm` / `...-xgxp`（合并行延迟 795，标签 hosting+proxy）；
    `202.85.53.25` → `HK-Tsing Yi-285532-xreg` / `...-xrpk`（1326，residential+proxy）。
  - 20:10 另一次快照里出现过 3 别名组：`51.158.243.91` → 三个 `NL-Haarlem-1582439-*`，合并行延迟 1025；
    之后探测刷新该组消失——别名数上限随实时数据变，合并逻辑不变。
  - 两次都对上了：合并行的 `names` 与 `dedupe=0` 同 IP 组逐节点逐一对上，`delay_ms` = 组内最优；
    排序键单调（可用 → 纯度降序 → 延迟升序）。
- 面板断言：线上 HTML 节点表头 = 节点/类型/延迟/出口 IP/地理位置/标签/纯度/关键词/可用，
  没有「门限」；合并开关默认勾选；`node tools/panel-nodes-smoke.mjs` 验了合并行、标签、
  dedupe=1/0 请求与勾选真实节点名。
- 运行态：重启只换了面板进程，301 节点、4 条端口条目（20001-20004）都在；
  `bin/mihomo -t runtime/config.yaml` = `test is successful`。
- 未验：环境没有浏览器，没做真实截图；用线上列头断言 + 渲染冒烟替代（任务允许断言级证据）。
  20:12 的线上快照里有 2 个节点可用（234ms / 335ms），「可用」分支在真实数据上也能走到。