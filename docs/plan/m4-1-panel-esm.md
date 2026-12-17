# M4-1 / item 239 + item 244 追加修复：面板拆成原生 ES modules（无构建）+ 事件委托 + 合并行测速 toast

> 任务来源：RFC v2.1 M4-1（`docs/PR_PLAN.md` 第 35 行）、item 239；ADR 0006。
> 基线：`guicaiyue/m4-1-panel-esm` 工作树起点 `9722daaa86b973d240703096fe59b1068c0574b0`（`origin/master` 同提交，开工时核对）。
> 分支：`refactor/m4-1-panel-esm`（只推 `origin`，不推/不改 `master`，不 tag、不发布）。
> PR：https://github.com/guicaiyue/mihomo-pool/pull/149
> 范围：只改面板静态前端、对应测试/工具/冒烟脚本与本文档；不碰 Python 后端、部署/危险区、`tests/run_all.py` 模块清单、`tests/fixtures/api_contract_snapshot.json`。
> item 244：claim `RUN 9f93909c-d4a6-4cac-85fe-06675706c9e8`（产品体验 v4 复验发现合并行单行测速 toast 取首个别名 853ms，与行最佳 285ms 不一致；2026-12-17 在本分支追加独立 commit 修复并补负例）。

## 自主执行依据

- 任务书（item 239 / RFC M4-1）与 `docs/PR_PLAN.md` M4-1 行、ADR 0006 明确要求拆分原生 ESM、去内联 handler、适配 5 个 smoke/测试/ui-audit、补静态 MIME/穿越/鉴权回归并将 5 个 smoke 保持独立入口（合并单入口是 M4-2）。
- 本次只改仓库内静态前端/测试/工具/计划文档；不触碰 Python 后端、部署/危险区/生产数据，无需等待审批；门禁结果与红绿证据全部实跑记录于本文。
- 范围外发现：基线测试 `test_mgr...test_a_port_it_could_not_check_is_unchecked_not_healthy` 因工作树路径哈希使 `free_ports(2)` 非升序而 5/5 稳定红；仅修正该测试先把两个端口排序（不改后端、不改断言强度），否则门禁无法满足 `run_all` 全绿。

## 加载记录

- 2026-12-17（M4-1 初版）：`mihomopool-dev` → `pipeline-dev` → `leader` → `neat-freak`
- 2026-12-17（item 244 追加修复轮）：`mihomopool-dev` → `pipeline-dev` → `leader` → `neat-freak`（顺序与本次交棒回执一致）
- 交棒前已按 `neat-freak` 清点：无未跟踪临时文件（忽略目录 `.local/` 仍为本地辅助，不入库），文档/计划与代码、门禁数字一致。

## 基线（动手前实测，2026-12-17，基线 `9722daaa86b9`）

| 项目 | 基线 |
| --- | --- |
| 环境 | Node `v26.13.1`；Python `.venv/bin/python` 3.14.10；本机无 Node 20（CI `.github/workflows/ci.yml` 用 Node 20） |
| `index.html` | 4201 行；4 个 `<script>`（主题 bootstrap、约 3000 行主脚本、classic `land.js`/`globe.js`）；49 处内联 `on*=`（45 处静态 markup + 4 处模板渲染串） |
| 单测 | `tests/run_all.py`：992 条，991 pass / 1 条基线环境 flake（`test_mgr.TestListenersSweep.test_a_port_it_could_not_check_is_unchecked_not_healthy`，`[20998] != [20900]`；本机工作树路径哈希令 `free_ports(2)` 非升序，5/5 复现；修测试排序后绿，见下） |
| 面板自查 | `node tools/ui-audit.mjs`：`52 pass / 0 warn / 0 fail · 14 项检查域`，`ui-audit: OK` |
| 对比度 | `node tools/contrast-check.mjs`：`42/42 过 4.5:1` |
| 面板 smoke | `node tools/panel-nodes-smoke.mjs` OK（`共 2 行 · 3 个节点`）；5 个 smoke 原均从 `index.html` 抽最后一个内联脚本塞 `vm.runInContext` |

## 目标与边界

- 无构建、无框架、无 npm 依赖、运行期无需 Node：`index.html` 只留头部主题 bootstrap（首帧定色）、`<div id="app"></div>`、模块入口和 classic `land.js`/`globe.js`；所有业务代码拆入 `static/js/*.js`，由浏览器原生 ESM 加载。
- 不引入 Nx/Turborepo/Bazel/pnpm/npm install；新增 `static/js/package.json` 仅为嵌套 `{"private":true,"type":"module"}`（浏览器忽略），**根目录不加 `"type":"module"`**（不影响 classic 脚本）。
- 功能与文案保持：item 221（节点测速并发/顺序/加载态）、item 228（延迟按作用域可见/缓存口径）及既有 5 个 smoke 的所有断言/输出不变；**5 个 smoke 仍保持独立入口**（单入口合并是 M4-2）。
- 事件约定：页面模板/JS 渲染串里所有内联 `on*=` 移除，统一 `data-act` / 固定 id + `document` 事件委托（`events.js`）；`change`/`input`/`keydown`/导航点击/节点滚动各自委托，键盘回车语义保留。
- 样式禁令继续适用（`app.css` 未改）：圆角 8/10/14/999、字号 11/12/13/14/16/20/22/26/30、字重 400/450/500/560/600/650、无新增颜色/阴影/渐变/emoji；`ui-audit` 扩展扫描 `static/js/**/*.js`。
- 禁止触碰：`server.py`、`mihomo_mgr.py`、`mihomo_pool/**`、端口范围/条目生产数据、NAS/.env/deploy/start/stop/Dockerfile/bin/mihomo/auth 门禁；`tests/run_all.py` 模块列表、`tests/fixtures/api_contract_snapshot.json` 不改。

## 模块清单与规模（最终工作树）

| 模块 | 行数 | 职责 |
| --- | ---: | --- |
| `static/js/templates.js` | 418 | 导出 `SHELL_HTML`：原页面骨架/静态模板（无内联 handler） |
| `static/js/events.js` | 133 | `onClick/onChange/onInput/onKeydown/onNavClick/onNodesScroll` 委托 + `bindDelegation` |
| `static/js/main.js` | 25 | 入口：`initStatic()`（注入模板/主题/端口表单）、`start()`（绑定+boot）；浏览器自动启动，Node 用 `__MPOOL_MANUAL_BOOT__` 控制 |
| `static/js/app.js` | 204 | `boot/enterPanel/refresh/refreshAfterPortsChange/doLogin/logout/doReload/refreshAll/resetRuntime` |
| `static/js/store.js` | 16 | `STATUS/LAST_LOAD/LAST_FAIL` 活绑定 + `setXxx/resetStore` |
| `static/js/api.js` | 22 | `token/tokenExpired/api`（真实 `fetch` + 401/错误语义） |
| `static/js/dom.js` | 31 | `$`、toast、主题循环、折叠、剪贴板、`bindThemeMedia` |
| `static/js/format.js` | 226 | 纯格式化/时间/掩码/转义/绑定解析 |
| `static/js/freshness.js` | 43 | 顶栏取数时刻/失败/未取三态 `paintFreshness` |
| `static/js/cards.js` | 473 | 概览卡、状态横幅/写盘横幅/鉴权横幅/运行卡等渲染 |
| `static/js/ipq.js` | 295 | 出口 IP/纯度/地理健康文案（纯） |
| `static/js/nodes.js` | 626 | 节点页状态/加载/测速全部并发队列/单节点/链式/启停/滚动跟随 |
| `static/js/nodes-view.js` | 400 | 节点行/延迟/出口 IP/地理/状态呈现（纯） |
| `static/js/ports.js` | 421 | 端口条目/分区/链式推荐/链路实测/成员选择/连接信息 |
| `static/js/ports-view.js` | 407 | 端口/分区/候选/连接信息/`credsWarn` 等呈现（纯） |
| `static/js/settings.js` | 44 | 设置保存/阈值提示预览 |
| `static/js/receipts.js` | 87 | 写盘/变更/重载回执文案（纯） |
| `static/js/sources.js` | 108 | 来源加载/刷新/启停/删除/cron |
| `static/js/sources-view.js` | 150 | 来源行/计数/cron 单元格（纯） |
| `static/js/history.js` | 61 | 历史版本加载/恢复 |
| `static/js/import.js` | 99 | URL/路径导入与回执 |
| `static/js/api-page.js` | 32 | API 示例构建/完整地址展开复制 |
| `static/js/api-snippets.js` | 92 | API 示例文案/告警（纯） |
| `static/js/package.json` | 1 | `{"private":true,"type":"module"}` |
| **JS 模块合计** | **4413** | 23 个 `.js` 模块（另有 1 行嵌套 package.json） |
| `index.html` | 27 | 壳：主题 bootstrap、`app.css?v=2`、`#app`、module 入口、`defer` classic `land.js`/`globe.js` |

- 纯模块集合：`format/store/receipts/sources-view/nodes-view/ports-view/ipq/api-snippets`；不引用 `document`/`fetch`/定时器，且仅依赖该集合内模块，可在无 DOM 的 Node 中直接 `import`（实测 `pure imports OK`）。
- 样式/模板：`index.html` 与 `templates.js`/各渲染模块均不含内联颜色/内联 handler；`ui-audit` 递归读取 `static/js/**/*.js` 与 `index.html` 合并审计。

## 关键实现决定与影响面

影响面：页面交互/文案/所有 API 路径与请求形状不变；静态资源新增 `/static/js/*.js`（登录前公开、现有 MIME/no-cache/穿越边界不变）；测试/工具适配；无 Python 后端、无状态文件格式、无部署件变化。

1. **入口与脚本顺序**：`<script type="module" src="/static/js/main.js"></script>` 负责同步注入 `SHELL_HTML` 并绑定事件；`land.js`/`globe.js` 保持 classic + `defer` 且文档顺序在 module 之后（ADR 0006）。本机 headless Chrome 实测验证：即便模块延迟 0.5s，module 仍在 `defer` classic 之前执行且已写入 `#app`；真实面板页面在 headless Chrome 下 DOM 已注入 `#pver`/`#p-home`/`#globe`，无未捕获 JS 错误（API 404 时正确显示登录层）。
2. **事件委托**：模板静态 handler 全改 `data-act`；节点行动作（`node-toggle/node-test/node-chain` 等）保留 `data-act` + `data-d`；`#pe-members` 的 `onchange` 改由 `events.js` 的委托 `change` 处理；`th[data-k]` 排序、导航按钮、节点滚动暂停跟随均由 `bindDelegation` 绑定。原 49 个内联 handler 全部有对应分支（逐项核对见 `events.js` 与测试）。
3. **模块状态**：`STATUS/LAST_LOAD/LAST_FAIL` 放 `store.js` 由 `setXxx` 写；`nodes.js` 导出 `setNodeTestFollow(v)` 与 `NTEST_STATE/NODE_TEST_ORDER_LOCK/NODE_TEST_FINAL_KEYS` 供事件/测试读取；`app.resetRuntime()` 清理 `enterPanel._tick`。无顶层 DOM 写（`main.js` 的自动启动仅浏览器入口，受 `__MPOOL_MANUAL_BOOT__` 关闭）。
4. **5 个 smoke 真跑 ESM**：新增 `tools/panel-runtime.mjs`（最小 fake DOM/document/localStorage/location/fetch 响应辅助）；5 个 smoke 改为设置 `__MPOOL_MANUAL_BOOT__=true`、注入全局后动态 `import('../static/js/main.js')`/各业务模块，用 fake `fetch` 驱动真实的 `api`/`loadNodes`/`testAll`/`loadPortEntries`/`savePortEntry`/`boot` 等；不再读 `index.html`、不再用 `vm.runInContext`，原有断言/输出全部保留。
5. **测试适配**：
   - `tests/test_panel_js.py`：新增 `panel_source()` 合并 `index.html + static/js/**/*.js`；旧直接从 index 抽函数的用例改为从合并源码抽；`TestSourceTruth` 改抽 `onClick` 驱动；`TestLocalPageRemoved` 改真实 ESM 导入驱动；`TestPanelScript` 重写为 ESM 合同（壳只 1 段主题内联脚本、每个模块 `node --check`、相对 import 图可达/无裸名/无外网、纯模块闭包、无内联 handler、模块 ≤1000 行、ui-audit 扫 JS）；`TestPanelSmokeScripts` 改钉 smokes 必须加载 `static/js/main.js`/共享 runtime、禁止 `vm.runInContext`；`TestGlobeWiring` 适配 `defer` classic 标签并保留全部控件契约；成员选择改钉委托 wiring。
   - `tests/test_api.py`：`test_panel_served` 适配壳并验证模板模块含 `pver/p-home`；`test_panel_has_no_inline_colours` 扫 HTTP 壳 + templates + 全部 `static/js`；新增 `test_static_esm_modules_served_publicly_with_js_mime`（登录前 200、JS MIME、no-cache、401 边界不变）；穿越/未知扩展名回归扩展 `static/js/../server.py`、`%2e%2e`、`missing.js`、`package.json` → 404。
   - `tests/test_docs.py`：`TestZoneTableColumns`/`TestEntryStatusBadge`/`TestPickContractInPanelSnippet` 改扫 `panel_source()`（文案迁到模板/渲染模块，断言强度不变）。
   - `tests/test_mgr.py`（仅测试排序修正，非功能改动）：`checked, unchecked = sorted(portpool.free_ports(2))`，消除基线端口池路径哈希非升序导致的环境 flake；不改变后端/断言内容。
   - `tools/ui-audit.mjs`：新增递归收集 `static/js/**/*.js` 与 `index.html` 合并审计；输出仍 `52 pass / 0 warn / 0 fail · 14 项检查域`。
6. **静态 HTTP 边界**：`server.py` 原有 `STATIC_TYPES[".js"] = "application/javascript; charset=utf-8"`、realpath 目录限制与 no-cache 逻辑保持不变；新增测试覆盖登录前可取、MIME、穿越 404；未改后端/契约快照。

## 负例红绿证据（临时改坏 → 跑红 → 按原字节恢复 → 复跑绿）

| 负例（临时注入） | 失败证据（节选） | 恢复后 |
| --- | --- | --- |
| 在 `static/js/templates.js` 末尾加 `// 负例：<button onclick="x()">` | `test_panel_js.TestPanelScript.test_shell_and_modules_have_no_inline_handlers_and_keep_classic_scripts` FAIL：`AssertionError: ... 仍残留内联 on*= 处理器` | `OK`；sha256 恢复一致 |
| 在 `static/js/format.js` 加 `import { x } from 'left-pad';` | `test_esm_modules_parse_and_graph_is_relative` FAIL：`static/js/format.js 有裸/外网模块引用：left-pad` | `OK`；sha256 恢复一致 |
| 把 `tools/panel-zones-smoke.mjs` 改为 `process.exit(0);` | `TestPanelSmokeScripts.test_the_smokes_render_the_real_page` FAIL：`'panel-runtime.mjs' not found` | `OK`；sha256 恢复一致 |

迁移中间态基线红：模板/逻辑搬进模块后、旧 `test_panel_js` 断言尚未适配时，`test_panel_js` 先红 118 tests / 14 failures + 1 error（旧断言仍读 index 内联脚本）；适配后 123 tests OK。基线既有 flake 见上（修排序前 5/5 红，后单跑 OK）。item 221/228 相关断言保持通过（`panel-nodes-smoke` 的 `release OK`/`conflict OK`/顺序锁与 5 smoke 全场景）。

未靠删测试/放宽断言变绿；测试数量由 992 增至 998（新增 `TestPanelScript` 5 条 + `test_api` 静态模块 1 条；其余为适配）。

## item 244 追加修复：合并行单行测速 toast 取 `nodeTestOutcome` 最佳结果（2026-12-17）

- **问题（产品体验 v4 复验）**：生产合并行（同出口 5 个别名）点单行「测速」，请求 `POST /api/v1/nodes/test {nodes:[blib,blge,blgc,blil,blgu]}`，回执 `blgc=285ms ok` 最佳、`blib=853ms timeout` 首名；行刷新显示 `HK-Tsing Yi-285532-blgc 别名 5 285ms 可用`，但 `runNodeTest` 完成 toast 取 `list[0]` 的 `d.delays[first]`，显示 `测速完成：HK-Tsing Yi-285532-blib 853ms`，与行/排序的最佳结果矛盾。
- **修复**：
  - `static/js/nodes-view.js` 新增纯函数 `nodeTestToastText(names,d,outcome)`：以 `nodeTestOutcome` 的 `delay_ms` 为唯一最佳值，按 `d.delays` 找对应最佳别名；成功输出 `测速完成：<最佳别名> <最佳ms>ms`（部分别名超时/无数值时仍取有数值的最佳别名）；链式成功输出 `链式测速完成：<最佳别名> <最佳ms>ms（路径 <path>，来源 <source>）`；链式失败保留 `链式失败（<名>）：<原因>`；全超时/失败输出 `测速完成，但没有测出延迟`（bad）。
  - `static/js/nodes.js` `runNodeTest` 对响应只计算一次 `outcome = nodeTestOutcome(list, d)`，合并行（`list.length > 1`）toast 走 `nodeTestToastText`；`list.length === 1` 完整保留原单节点 toast 分支（普通/链式/无延迟）；`NTEST_STATE` 仍写同一份 `outcome`，不改数据写入/排序/缓存/后端/API/item 221/item 228 行为；请求体仍按行传入全部 5 个别名。
  - `tools/panel-nodes-smoke.mjs` 补合并行场景：`fast=853, slow=285` 时 toast 断言 `测速完成：slow 285ms`。
- **影响面清单**：
  - 接口/字段：不改 `/api/v1/nodes/test` 请求/返回、不新增字段；只改前端 toast 文案选择；API 调用路径/次数不变。
  - 状态文件/落盘/迁移：无；`runtime/`、`configs/` 不触碰；`NTEST_STATE` 仍按 `nodeTestOutcome` 写同一形状。
  - 计数/不变量：行最佳延迟 = toast 最佳延迟 = `nodeTestOutcome(list,d).delay_ms`；单节点 `list=[x]` 输出与修复前逐字一致；请求 `nodes` 列表仍完整包含合并行全部别名。
  - 调用方/消费者：仅节点页单行「测速」toast（`testNodeRow` → `runNodeTest`）；`testAll` 摘要、排序、行渲染、item 228 单节点保留逻辑均未改。
  - 失败/空/缺字段/未知/恢复：合并行全部超时/缺 `delays` → `测速完成，但没有测出延迟`（错误态）；部分结果有数值 → 取最佳有数值别名；链式失败 → 保留失败原因且错误态；单节点各分支原样；请求异常仍走原 `catch(e) { toast(e.message,1) }` 与状态恢复。
- **负例先红后绿（同一分支，先写测试跑在旧实现上）**：
  - 测试：`tests/test_panel_js.py` 新增 `TestMergedNodeTestToast.test_merged_row_toast_uses_node_test_outcome_best`（真 import `main.js`/`nodes.js` + 共享 runtime 驱动 `runNodeTest`，用假 `fetch` 返回 5 别名回执；覆盖合并成功/部分结果/全超时/链式失败/链式成功/单节点普通/单节点链式/单节点超时）。
  - 修复前红（命令 `cd tests && ../.venv/bin/python -m unittest test_panel_js.TestMergedNodeTestToast`，rc=1，1 failure）：
    - `FAIL 合并行 toast 取最佳别名与最佳延迟 → {"text":"测速完成：HK-Tsing Yi-285532-blib 853ms","bad":false}`
    - `FAIL 合并行 toast 不取首个别名/853ms → 测速完成：HK-Tsing Yi-285532-blib 853ms`
    - `FAIL 部分结果只取有数值的最佳别名 → {"text":"测速完成，但没有测出延迟","bad":true}`（旧代码只看首别名 `'x'`）
    - `FAIL 合并行链式成功取最佳并带路径来源 → {"text":"测速完成：a 120ms","bad":false}`（旧代码取 `list[0]` 120 而非最佳 `b` 90）
    - 单节点 3 条原行为断言此时已绿（普通 637ms / 链式 156ms / 超时无延迟），锁住「保留单节点 toast 原行为」。
  - 修复后绿（同命令，rc=0）：`Ran 1 test in 0.036s` / `OK`；`tools/panel-nodes-smoke.mjs` 输出 `panel-nodes-smoke: merged toast OK · 测速完成：slow 285ms`。
- **改动文件（item 244）**：`static/js/nodes-view.js`、`static/js/nodes.js`、`tests/test_panel_js.py`、`tools/panel-nodes-smoke.mjs`；独立 commit（不合并/不 tag/不 push master）。

## 门禁与界回归现跑结果（M4-1 初版，2026-12-17，3 连绿）

- 全量单测 3 连绿：
  - 第 1 次：`Ran 998 tests in 65.359s`，`OK`，`998/998 passed`（rc=0）
  - 第 2 次：`Ran 998 tests in 65.456s`，`OK`，`998/998 passed`（rc=0）
  - 第 3 次：`Ran 998 tests in 65.598s`，`OK`，`998/998 passed`（rc=0）
- `tests/test_panel_js.py`：`Ran 123 tests in 3.086s`，`OK`（含 5 个 smoke 子进程；旧 `test_panel_js` 43 次 node 子进程在 ADR 记为约 15.4s；单入口合并仍按计划留 M4-2）
- `node tools/ui-audit.mjs`（3 次）：`52 pass / 0 warn / 0 fail  ·  14 项检查域`，`ui-audit: OK`
- `node tools/contrast-check.mjs`（3 次）：`42/42 过 4.5:1`
- 5 个 smoke 独立运行（rc=0）：
  - `panel-nodes-smoke`：`conflict OK · 冲突原因可读 / 按钮与行状态恢复`（含 `panel-nodes-smoke: OK`、`共 2 行 · 3 个节点`、`release OK`）
  - `panel-zones-smoke`：`OK · 手写 1 行 / 分区 2 行`
  - `panel-members-smoke`：`OK`（random 新成员/鼠标取消/筛选保留/chain 新与编辑）
  - `panel-freshness-smoke`：`OK · 数据取于 / 这次没取到 / 还没取到 三种状态都验过`
  - `panel-auth-smoke`：`OK`（no-token / example-token / strong-token / auth-required）
- ESM 语法：23 个 `static/js/**/*.js` 全部 `node --check` 通过；Node 纯模块无 DOM 导入实测通过；Node 20 语法只使用标准 ESM/ES2020 特性，本机无 Node 20 二进制，由 CI `node-version: "20"` 验证。

## item 244 追加修复后门禁（2026-12-17，最终改动）

- `tests/run_all.py`：`Ran 999 tests in 63.781s`，`OK`，`999/999 passed`（rc=0，0 skip；较初版新增 item 244 1 条回归）
- `tests/test_panel_js.py`：`Ran 124 tests in 3.043s`，`OK`（含新 `TestMergedNodeTestToast`）
- `node tools/ui-audit.mjs`：`52 pass / 0 warn / 0 fail  ·  14 项检查域`，`ui-audit: OK`
- `node tools/contrast-check.mjs`：`42/42 过 4.5:1`
- 5 个 panel smoke 独立运行全 rc=0；`panel-nodes-smoke` 新增并打印 `panel-nodes-smoke: merged toast OK · 测速完成：slow 285ms`；其余输出不变（zones `手写 1 行 / 分区 2 行`、members `OK`、freshness 三态、auth 4 场景）。

## 改动文件清单

- 新增：`static/js/`（23 个 `.js` + `package.json`）、`tools/panel-runtime.mjs`、`docs/plan/m4-1-panel-esm.md`。
- 修改：`index.html`、`tests/test_panel_js.py`、`tests/test_api.py`、`tests/test_docs.py`、`tests/test_mgr.py`（仅排序测试修正）、`tools/ui-audit.mjs`、5 个 `tools/panel-*-smoke.mjs`；item 244 追加 `static/js/nodes-view.js`、`static/js/nodes.js`（已在原 M4-1 静态前端范围内）。
- 未改：`server.py`、`mihomo_mgr.py`、`mihomo_pool/**`、`tests/run_all.py`、`tests/fixtures/api_contract_snapshot.json`、`tests/test_contract.py`、部署/NAS/.env/bin/端口数据/鉴权门禁；`git diff --name-only` 不含危险区。

## 回滚

- 纯仓库静态前端/测试/文档改动：`git revert <merge-or-commit>` 即可完全回滚；无状态文件/接口/数据库/部署变更。
- 回滚后 `index.html` 恢复原内联脚本，5 个 smoke 恢复原 `vm` 驱动；`static/js/` 与 `tools/panel-runtime.mjs` 删除；基线门禁回到 992 条（`test_mgr` 排序修正可单独保留或随 revert 还原，均不影响产品行为）。
- 风险：浏览器原生 ESM 需要现代浏览器；模块 `.js` MIME/no-cache 已由静态 HTTP 测试钉住；globe/land classic 顺序由真实 headless Chrome 与本机顺序实验验证；无运行时 Node/构建依赖。

## todo

- [x] 1. 写 plan 与加载记录，记录基线（4201 行/4 script/49 handler、992 tests、52/0/0、42/42）。
- [x] 2. 拆出 `static/js` 23 个原生 ESM 模块，模板进 `templates.js`，`index.html` 壳化保留主题 bootstrap。
- [x] 3. 移除全部内联 `on*=` 改 `data-act`/事件委托；保持 item 221/228 行为与文案。
- [x] 4. 5 个 smoke 改真 import ESM + 共享 runtime，保留独立入口、原断言/输出。
- [x] 5. 适配 `test_panel_js`/`test_api`/`test_docs`/`test_mgr`/`ui-audit`，新增 ESM 语法/import 图/纯模块/无 handler/静态 MIME 与穿越/登录前访问回归。
- [x] 6. 负例红绿证据（内联 handler、裸 import、空壳 smoke）并恢复校验哈希。
- [x] 7. 门禁 3 连绿 + 5 smoke 独立运行 + headless Chrome 页面注入验证。
- [x] 8. 交棒前清场、核对 plan 与最终改动/数字一致；提交推 `origin` 分支并开 PR。
- [x] 9. item 244：合并行单行测速 toast 改用 `nodeTestOutcome` 最佳别名/延迟（单节点原行为保留），补 `TestMergedNodeTestToast` 负例先红后绿、nodes smoke 场景，更新 plan/PR 并追加独立 commit。
