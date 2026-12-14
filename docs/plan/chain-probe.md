# item 162 · 指定中转对目标实测（一次性链路）

## 用户目标

产品体验 bot 补测：「节点 23 行全直连，只找到自动取路；请核实并支持**指定中转节点对目标测速**、
显示**实际路径与延迟**。」

现状只有「链式推荐」（自动挑中转，`suggest_chains`）与 chain 端口条目
（`create_chain_entries` / `apply_chain_plans`）。没有「手动选目标 + 中转，打一次实测并回显
真实路径」的入口。本轮补一个一次性实测：不建端口条目、不改持久状态。

## 基线（动手前实测，本工作树 9cb8c89）

| 项目 | 基线 |
|---|---|
| `.venv/bin/python tests/run_all.py` | `Ran 767 tests ... OK`，`767/767 passed` |
| `node tools/ui-audit.mjs` | `52 pass / 0 warn / 0 fail`，14 项检查域，`ui-audit: OK` |
| `node tools/contrast-check.mjs` | `42/42 过 4.5:1` |
| `index.html` | 3048 行 / 195104 字节 |
| `static/app.css` | 404 行 |
| `mihomo_mgr.py` / `server.py` | 6539 行 / 1033 行 |
| `tests/test_mgr.py` | 7690 行 |

内核实测（本机 scratch 实例，v1.19.33，不碰生产）：`PUT /configs?force=true` 载入临时
配置后，`GET /proxies/<name>` 的 `dialer-proxy` 字段就是内核真正生效的拨号代理；不在任何
组里的 proxy 也会出现在 `/proxies`，且 `/proxies/<name>/delay` 可用。结论：**路径必须从
`/proxies` 的 `dialer-proxy` 读，不能拿请求参数冒充**。

## 方案

### 后端 `POST /api/v1/chains/probe`

请求：`{"target": "<节点名>", "transit": "<节点名>"}`。

回执（HTTP 200，`ok=true` 表示请求被受理并执行完）：

```
{ ok, reachable, status: ok|fail,
  target, transit,
  latency_ms, target_delay_ms, target_state: ok|slow|timeout,
  transit_delay_ms, transit_slow,
  path: ["目标","中转", ...] | null,
  path_source: "kernel" | "kernel-missing", path_note, kernel_dialer,
  reason, detail,
  test_url, timeout_ms, max_s,
  started_ts, probed_at, elapsed_ms,
  temp: {name, written, loaded, removed, restore_ok, restore_error, note} }
```

- 入参（空 / 不在当前池 / 已停用 / 目标=中转）→ 400 + 可读原因（`ValueError`）。
- 可受理但测不了（目标没有测速值 / 中转没数值 / 内核不可用 / 配置拒绝）→ 409 + 可读原因
  （`PoolError`，与项目现有错误口径一致）。
- 目标「有测速值」包括上一轮记成 `"x"` 的 timeout：链式实测正是要救这类节点；只有**从没进过
  任何一轮测速**的目标才按「目标没有测速值」拒绝。中转必须有数值（「中转不可用」）。
- 延迟：同源 `Controller` 的 `/proxies/<name>/delay`，URL 取 `settings["test_url"]`，`timeout_ms`
  与 `refresh_delays()` 同一公式 `min(3000, max(1000, max_ms*3))`。
- 路径：读 `GET /proxies` 里临时代理的 `dialer-proxy`，沿链最多跟 4 跳；内核没给就
  `path=null` + `path_source=kernel-missing` + `path_note` 明写「内核没给路径」，不拿请求里
  的中转冒充。
- 临时配置：读当前 `runtime/config.yaml`，追加一条 `POOL-PROBE-<hash>`（复制目标字段 +
  `dialer-proxy: <中转>`），写 `runtime/config.yaml.chainprobe.<hash>.tmp`、`PUT /configs`
  下发；测完在 `finally` 里 `PUT /configs` 回原 `runtime/config.yaml` 并删临时文件。失败也清理。
  `runtime/port_entries.json`、`configs/sources.json` 全程只读，前后 sha 必须一致（用例钉住）。
- 时长上限：两次配置重载各 8 秒 + 测速内核 3 秒超时（HTTP 最长 8 秒）+ 回执开销
  → `max_s = 30`（探活 1s + 两次重载 8s+8s + 读 /proxies 5s + 测速 8s），回执带出；面板按钮同时有 35 秒前端兜底，按钮不会永远转。

### 面板

端口页「链式推荐」旁边新增「手动链路实测」块：目标、中转两个下拉（只列未停用节点，
带延迟），点「实测这条链路」后结果留在页面上（不是 toast）：进行中 / 通（实测延迟 + 实际
路径 + 临时配置已删除的回执）/ 不通（原因首行 + 全文 title）/ 测不了（409 原因）。
链式推荐每行加「实测这条」，把该行目标与首选中转填进块里并立刻打一次。

## TODO

- [x] 先写红用例：`tests/test_mgr.py` 的 `TestChainProbe`（入参/状态/路径来源/清理/sha 不变/超时）
- [x] 先写红用例：`tests/test_api.py` 新路由（400/409/200 透传）
- [x] 先写红用例：`tests/test_panel_js.py` 结果渲染（通/不通/内核没给路径/进行中）
- [x] 实现 `Controller.proxy_delay_detail` + `Controller.load_config(timeout=)`（后者向后兼容）
- [x] 实现 `Pool.probe_chain()`、`POST /api/v1/chains/probe`
- [x] 面板 HTML/JS：手动链路块 + 链式推荐行内「实测这条」+ 结果回看
- [x] README 路由与口径、docs/plan 本文件同步
- [x] 门禁三连（run_all / ui-audit / contrast-check）实跑并贴数字
- [x] rebase 最新 master；起 PR、盯 CI、按 review 修后回报

## 未覆盖 / 取舍

- `proxy-providers` 提供的落点节点没有可复制的字段，临时链建不出来：按「配置拒绝」回原因，
  与现有 chain 条目的限制一致，不在本轮扩。
- 临时下发会重建一次 listener（与任何一次 reload 同代价）；因此整段持 `_lock`，避免别的
  reload 在测速窗口里把临时配置冲掉。

## 结果

### 先红（实现前，本工作树实跑）

- `tests.test_mgr.TestChainProbe`：16 个用例全 `ERROR AttributeError: 'Pool' object has no attribute 'probe_chain'`。
- `tests.test_api` 三个新用例：`404 != 400/409`（路由不存在）。
- `tests.test_panel_js.TestChainProbePanel`：5 个全失败，`index.html 里找不到 function chainProbeFirstLine / runChainProbe`。

### 后绿（rebase 350ae6b 之后）

- 门禁：`797/797 passed`（以最终轮为准）；ui-audit `52 pass / 0 warn / 0 fail · 14 项检查域`；
  contrast `42/42 过 4.5:1`；`tests/test_panel_js` 连跑 3 次全绿。
- 真实内核端到端（本机 v1.19.33，全部在 `.local/scratch` 临时目录，两跳本地 SOCKS5 中继）：
  `probe_chain("A-target","B-transit")` → `reachable:true`、`latency_ms:1`、
  `path:["A-target","B-transit"]`、`path_source:"kernel"`、
  `temp: {removed:true, restore_ok:true}`；`runtime/port_entries.json` 与
  `configs/sources.json` 前后 sha 一致；重载后 `/proxies` 里已无 `POOL-PROBE-*`。
- 未做真实公网节点实测：本地 e2e 已覆盖「临时下发 → 内核读路径 → 测延迟 → 清理」全链路；
  线上节点名与延迟以用户环境为准，未在生产实例上跑（本轮不部署）。

### 未覆盖 / 取舍

- `proxy-providers` 落点节点按「配置拒绝」回原因（与 chain 端口条目同一限制），未扩成
  自动物化 provider 节点。
- 临时下发会重建一次 listener（与任何一次 reload 同代价）；整段持 `_lock` 防止别的
  reload 把临时配置冲掉，代价是这最多几十秒内其它写操作排队。
- 结果区是页面内持久（切页回来还在），刷新浏览器会丢；没有落盘/多端同步（一次性实测，
  与现有「测通」结果同一口径）。
