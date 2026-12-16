# PR-A 面板清理：删本地节点页面（item 208）+ 精简节点页（item 210）

> 分支 `fix/pr-a-panel-cleanup`，从 `origin/master` `a11604c` 切出。只推 `origin`（fork），不碰 `upstream`、不推 `master`。
> 任务书：`/home/xirizhi/.orca/bots/mihomo-pool/scratch/pr-a-spec.md`；同批 RUN `cd7fb07f-353f-455f-a2a6-90f9016900c4`。
> 两个 item 同一个 PR、分别验收：item 208（删本地节点菜单/页面，后端 local 保留）、item 210（节点页精简 + 节点数与来源页同源）。

## 加载记录

- `mihomopool-dev` → `pipeline-dev` → `leader` → `neat-freak`

（按实际 `skill` 工具加载顺序；交棒前把 `neat-freak` 补进这一行，与回执「已加载」逐项一致。）

## 基线（动手前实测，2026-12-17）

- 分支起点：`master` = `origin/master` `a11604cc825f2ce0b55ca139bbb2df45dcec2380`（M0-2 完成）。
- 门禁现跑：`.venv/bin/python tests/run_all.py` → `854/854 passed`，`OK`，0 skip（67.9s）；
  `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`；
  `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。
- 前端现状（按代码实际，不照抄任务书里的旧名字）：
  - 侧栏有 `data-p="local"` 按钮，`#p-local` 页面整段，`loadLocal/localNodeText/localIpText/localNoteText/localRowsOk/saveNodeName/updMerge` 等函数；`index.html` 无 `PAGE_TITLES`、无 hash 路由分支（旧 `#local` 本来就不触发任何路由，默认页始终是 `#p-home.act`）。
  - 节点页有 4 个按钮（导出所选配置/批量禁用/批量启用/清空勾选）、`#src-filter` 下拉、勾选列 `#sel-all` + `.node-ck`、`SELECTED` / `exportSelected` / `bulkToggle` / `clearSelection` / `syncSelAll` / `toggleSel` / `toggleAllNodes`；列：勾选/节点/类型/延迟/出口 IP/地理位置/标签/最短路径/纯度/关键词/可用/操作。
  - `/api/v1/nodes` 行里 `quality` 是 `node_quality[name]` 整块，已有实测 `lat`/`lon`（`mihomo_mgr.py` `_check_ip_quality` 写入、`nodes_view` 原样带回）；`geo` 是 `node_geo()` 的坐标（实测优先、否则国家质心）。PR-A 不改后端、不改 M0-2 契约快照。

## 方案

### item 208：删本地节点菜单/页面，保留后端边界

- 删除：侧栏 `data-p="local"` 按钮（含 svg/文案）、`#p-local` 页面整段、`refreshAll`/导航点击里的 `local` 分支、`loadLocal` / `localNodeText` / `localIpText` / `localNoteText` / `localRowsOk` / `saveNodeName` / `updMerge`、设置页「本地节点名称」措辞、API 示例里指向「本地节点」页的文案（改为本机 CF 节点并注明 `/local-node.yaml` 公开下载保留）。面板全页不再出现「本地节点」菜单/页面入口。
- 旧链接 `#local`：面板本来没有 hash 路由，`/#local` 仍落到默认 `#p-home.act`，不白屏、不报错；补一条渲染断言。
- 边界不动：`GET /api/v1/local`、`/local-node.yaml`、`/local-merged.yaml`、`runtime/local.json`、`save_local_node_file` 与相关后端测试（`test_mgr.py` / `test_api.py` / `test_contract.py`）全部保留。

### item 210：节点页精简

1. **删按钮与勾选**：删「导出所选配置 / 批量禁用 / 批量启用 / 清空勾选」四个按钮及 `exportSelected` / `bulkToggle` / `clearSelection` / `syncSelAll` / `SELECTED` / `toggleSel` / `toggleAllNodes` / 勾选列 / 全选 / 行 `.sel`；保留行内「启用/禁用」按钮，仍按合并行内真实节点名走 `POST /api/v1/nodes/bulk`（单节点/同 IP 组一次请求）。后端 `/api/v1/nodes/export` 与 `/api/v1/nodes/bulk` 路由保留（API 兼容，面板无导出/批量入口）。
2. **删来源下拉**：删 `#src-filter`、标签、`#src-filter-info` 与 `loadNodes` 里的来源过滤、`loadSources` 里回填下拉的代码；后端参数语义不变。
3. **列精简**：表头固定为 **节点 / 延迟 / 出口 IP / 地理位置 / 状态 / 操作**（6 列）。移除勾选、类型、标签、最短路径、纯度、关键词列及其前端渲染（`qcell` / `qualityCoverageNote` / `pathCell` / `tagText` / `TAG_TEXT` / `IPQ_SRC_TOTAL` 不再有消费方，一并删除；`infoAgeNote` 仍用于地理位置情报年龄）。
   - 状态列沿用 `availCell`（可用 / 超时 / 未测 / 已停用 / 未判，判据只认服务端 `availability`）；延迟列沿用 `delayCellHtml`。
   - 操作列保留行内启停；页顶保留「测速全部」；节点级链式配置/链式延迟属 item 207（PR-C），本轮不造假的「测速/链式」行内按钮；端口页「手动链路实测」入口不动，节点页提示句保留。
4. **地理位置含经纬度**：
   - 取 `/api/v1/nodes` 每行已有的 `quality.lat` / `quality.lon`（`node_quality` 实测值）；缺任一字段时显示「未定位」，无地理情报时显示「—」，不拿国家质心/猜值冒充实测经纬度。
   - 渲染路径：`geoCoords(n)` / `geoCoordText(n)` → `geoCellHtml(n, IPQ_TTL, d.ipq_health)`；可见文字 = 国家 · 城市 + 经纬度（如 `52.3676, 4.9041`），`title` 同时写出口 IP（若已有）、纬度/经度、情报年龄与复用窗口。item 206 接入时只要保证 `/api/v1/nodes` 行里继续带 `quality.lat/lon`（或扩展 `geoCoords` 读取字段）即可，无需改列结构。
   - 概览地球仪不动；渲染不触发额外 IP 分析（`loadNodes` 只读 `/api/v1/nodes` 与 `/api/v1/sources`）。
5. **节点数与来源页同源**：
   - 口径：节点页写 `共 N 行 · M 个节点`。`N` = 当前 `/api/v1/nodes` 返回的（合并后）表格行数；`M` = 真实节点数 = 来源页「进配置」合计，即 `/api/v1/sources` 里所有启用且 `file_state=ok` 的来源的 `merged_count` 之和（`sourcesRealNodeTotal`；任一启用来源缺 `merged_count` 或文件读不到都返回 unknown，不让部分和冒充总数）。按出口 IP 合并只减少行数，不减少真实节点数；禁用节点仍在来源文件/合并配置里，计入真实节点数，与来源页「进配置」一致（与概览卡 `status.node_count` 的「当前启用节点数」口径不同，不混用）。
   - 缺字段/失败/空：`/api/v1/sources` 缺失、启用来源缺 `merged_count` → 写「节点数未知（来源页没给进配置合计）」，不写 0；`/api/v1/sources` 请求失败 → 写「节点数没取到：<原因>」，不沿用旧数冒充；`/api/v1/nodes` 请求失败 → 写「节点数没取到：<原因>」；首次加载显示「正在读取节点数…」；来源列表为空且无行 → 「还没有节点」；行数为 0 但来源页有数 → 如实分开写。
   - 刷新路径：`loadNodes()` 同时拉 `/api/v1/nodes` 与 `/api/v1/sources` 并调用 `nodesCountText(d, src, shown)`；`loadSources()` 拿到新来源回执后用同一份 `nodesCountText` 重画节点页计数（隐藏页也同步）；进入节点页、点「过滤/测速全部/只看可用/按出口 IP 合并/刷新顶栏」都走 `loadNodes()`；导入/手动刷新订阅/启停删除来源都经 `loadSources()` 更新，恢复历史成功后调 `loadHistory();loadSources();loadNodes();refresh()`；后台定时刷新（item 209 落地后）不改面板轮询约定，下次打开/刷新节点页即按同源回执更新。
6. **测试**：
   - `tests/test_panel_js.py`：本地页用例改为「不存在」断言（无 `data-p="local"`、`#p-local`、`loadLocal`/`local*` 函数、无「本地节点」菜单文案、旧 `#local` 落默认页不报错）；节点页断言无四按钮/勾选列/全选/来源下拉/`exportSelected`/`bulkToggle`/`clearSelection`/`SELECTED`，新列集合与经纬度渲染（有值显示、缺字段不编造），`nodesCountText`/`sourcesRealNodeTotal` 与来源页口径一致及首次/失败/空列表/缺字段边界，接线断言（`loadNodes` 拉 sources、`loadSources` 重画计数）；保留并更新 `TestNodesPageNumbers` / `TestIpqHealthText` / `TestIpqExportStates` / `TestChangeReceipts` / `TestStateWriteTruth` / `TestPanelSmokeScripts`，只删被删功能对应断言并补「不存在」断言。
   - `tools/panel-nodes-smoke.mjs`：按新列/新计数/经纬度/无勾选改渲染冒烟；仍真跑 `index.html` 内联脚本。
   - 反向验证：临时恢复 `data-p="local"`、恢复一个按钮、恢复一个旧列、让 `geoCoords` 编造坐标、让计数退回 `0`，各自跑对应用例确认变红后还原。
7. **文档**：README 更新本地页已移除（后端公开下载保留）、节点页按钮/列/计数口径/经纬度/来源下拉已删的现行描述；`docs/TEST_PLAN.md` / `docs/ARCHITECTURE.md` 保留 827/854 历史基线并更新当前用例数（以当轮门禁输出为准）；`docs/API_CONTRACT.md` 不动（无后端路由/字段变更）。

## 范围 / 审批 / 回滚

- 只改 `index.html`、`static/app.css`、`tests/test_panel_js.py`、`tools/panel-nodes-smoke.mjs`、`README.md`、`docs/plan/pr-a-panel-cleanup.md`、`docs/TEST_PLAN.md`、`docs/ARCHITECTURE.md`（如计数需要）；不改后端、不改契约快照、不改 `runtime/`/`configs/`/`bin/`/`.env`/`deploy/`。
- 不碰 danger（生产端口段、NAS compose/.env/`MPOOL_TAG`、deploy/start/stop、鉴权/`MPOOL_TOKEN`、`bin/mihomo`）；不 tag、不发布；只推 `origin` 工作分支。
- 回滚：`git revert` 本 PR 提交即可（纯面板前端/测试/文档改动，无状态迁移、无后端契约变更）。

## todo

- [x] 1. 写 plan（本文件）与加载记录；记录基线门禁数字。
- [x] 2. 删本地节点菜单/页面/JS/CSS/文案，改 API 示例措辞；加「不存在」与 `#local` 回落断言。
- [x] 3. 删节点页四按钮/勾选/来源下拉及相关函数；精简为 6 列并接上经纬度渲染。
- [x] 4. 实现 `sourcesRealNodeTotal` / `nodesCountText` 与 `loadNodes`/`loadSources` 同源刷新路径及失败/空/缺字段文案。
- [x] 5. 更新 `tests/test_panel_js.py` 与 `tools/panel-nodes-smoke.mjs`（删旧功能断言 + 新增不存在/新行为断言 + 边界）。
- [x] 6. 反向验证（恢复入口/按钮/旧列/编造坐标/写 0 各自能红）并记录。
- [x] 7. 门禁三条现跑全绿 0 skip；界面回归连跑 ≥3 次（L2：列/位置字段/计数刷新）。
- [x] 8. 更新 README / TEST_PLAN / ARCHITECTURE 当前口径与计数；neat-freak 清场。
- [x] 9. 提交推 `origin` 工作分支，附 `mihomopool.check` 事件回执（branch/head sha/plan/PR 信息）。
- [x] 10. 退回修复：`restore()` 成功后补 `loadHistory();loadSources();loadNodes();refresh()`，并补断言钉住 restore 路径（反向验证会红）。

## 验收映射（item 208 / item 210）

- item 208：面板无本地节点菜单/页面/JS/CSS/文案；`#local` 回落默认页；后端 local 路由/下载/身份数据与测试保留；测试含不存在断言与反向验证；文档写明页面已移除、后端保留。
- item 210：四按钮/勾选/来源下拉/对应函数全部删除；新列集合与经纬度渲染（缺字段不编造）；节点数按来源页「进配置」口径同源一致并在导入/刷新后同步，首次/失败/空/缺字段不写错数/0；无额外 IP 分析；后端 export/bulk 保留无 UI 入口；README/TEST_PLAN/ARCHITECTURE 同步。

## 结果

- 改动文件：`index.html`、`static/app.css`、`tests/test_panel_js.py`、`tools/panel-nodes-smoke.mjs`、`README.md`、`docs/TEST_PLAN.md`、`docs/ARCHITECTURE.md`、本 plan。未改后端/契约快照/`runtime/`/`configs/`/`bin/`/`.env`/`deploy/`/`pipeline.conf`；未碰 danger/生产/NAS；不 tag、不发布。
- item 208：删 `data-p="local"` 菜单、`#p-local` 页面、`loadLocal/localNodeText/localIpText/localNoteText/localRowsOk/saveNodeName/updMerge` 与相关文案（含设置页「本地节点名称」、API 示例指向本地页的句子）；`index.html` 已无「本地节点」入口/死函数；旧 `#local` 无 hash 路由、默认 `#p-home.act` 不报错；后端 `/api/v1/local`、`/local-node.yaml`、`/local-merged.yaml`、`runtime/local.json`、`save_local_node_file` 与后端 local 测试保留。
- item 210：删 4 个按钮、勾选列/全选/`SELECTED`/`exportSelected`/`bulkToggle`/`clearSelection`/`syncSelAll`/`toggleSel`/`toggleAllNodes`、`#src-filter` 与来源筛选；列固定为 节点/延迟/出口 IP/地理位置/状态/操作（6 列），移除类型/标签/最短路径/纯度/关键词列及无消费方函数 `qcell/qualityCoverageNote/pathCell/tagText/TAG_TEXT/IPQ_SRC_TOTAL`；行内启停仍走 `/api/v1/nodes/bulk`（单节点/同 IP 组），后端 export/bulk 路由保留无导出入口。
- 位置列：`geoCoords(n)` 读 `/api/v1/nodes` 行里已有的 `quality.lat/lon`（实测）；可见文字显示国家 · 城市 + `lat, lon`（4 位小数），`title` 同时写出口 IP、纬度/经度、情报年龄；缺字段/半个坐标显示「未定位」、无地理情报显示「—」，不拿 `geo` 国家质心或节点名编造；item 206 接入点就是保证行里继续带 `quality.lat/lon`（或扩展 `geoCoords`）。概览地球仪未动；渲染只读 `/api/v1/nodes` 与 `/api/v1/sources`，不触发额外 IP 分析。
- 节点数口径/刷新：`sourcesRealNodeTotal` 汇总启用且 `file_state=ok` 来源的 `merged_count`（与来源页「进配置」同源），任一启用来源缺字段/读不到都返回 unknown；`nodesCountText` 输出 `共 N 行 · M 个节点`（N 合并后行数、M 真实节点数），过滤时写 `过滤后 N / M 行 · K 个节点`；首次「正在读取节点数…」，节点/来源请求失败写「节点数没取到：原因」，缺字段写「节点数未知（…）」，空写「还没有节点」，均不写 0。`loadNodes()` 拉 nodes+sources 并画计数；`loadSources()` 拿到新来源回执后用同一份函数重画（导入/手动刷新/启停删除来源后同步；恢复历史成功后调 `loadHistory();loadSources();loadNodes();refresh()`，来源列表、历史列表与节点页计数一起更新；隐藏页也更新）；进入/刷新节点页、过滤/排序/只看可用/按出口 IP 合并/测速全部都走 `loadNodes()`；后台定时刷新（item 209 落地后）不改面板轮询约定，下次打开/刷新节点页按同源回执更新。
- 反向验证（均恢复后复跑绿）：
  - 恢复 `data-p="local"` 菜单 → `TestLocalPageRemoved.test_menu_page_and_frontend_functions_are_gone` 红；
  - 恢复「导出所选配置」按钮 → `TestNodesPageCleanup.test_removed_controls_and_trimmed_columns` 红；
  - 恢复勾选列 `#sel-all` → 同上红；
  - 恢复旧列「纯度」表头 → 同上红；
  - `geoCoords` 在缺字段时编造 `{lat:0,lon:0}` → `TestNodesPageNumbers.test_cells_and_header_say_when_the_numbers_were_measured` 红；
  - `nodesCountText` 缺字段时写 `0 个节点` → `TestNodesPageCleanup.test_nodes_count_matches_sources_page_and_edges` 红。
  - `restore()` 退回只调 `refresh()`（去掉 `loadSources();loadNodes()`）→ `TestNodesPageCleanup.test_nodes_count_refreshes_on_load_and_source_changes` 红（run 7372 退回修复时实测）。
- 门禁（2026-12-17，三条一起现跑，连跑 3 次全绿，0 skip）：
  - 第 1 次：`854/854 passed`（`Ran 854 tests in 67.325s`，`OK`）；ui-audit `52 pass / 0 warn / 0 fail · 14 项检查域`；contrast `42/42 过 4.5:1`；`rc=0`，67s。
  - 第 2 次：`854/854 passed`（66.525s）；ui-audit 52/0/0；contrast 42/42；`rc=0`，67s。
  - 第 3 次：`854/854 passed`（67.704s）；ui-audit 52/0/0；contrast 42/42；`rc=0`，68s。
  - 基线（动手前）：854/854（67.882s）、52 pass / 0 warn / 0 fail、42/42；用例数不变（本地页 6 条改为不存在/回落/边界 3 条，新增节点页清理与计数同源 3 条）。
- 退回修复（run 7372，2026-12-17）：检查指出 `restore()` 只调 `refresh()` 未调 `loadSources()/loadNodes()`，恢复历史后来源列表与节点页计数不同步。已改 `restore()` 成功路径为 `loadHistory();loadSources();loadNodes();refresh()`；在 `TestNodesPageCleanup.test_nodes_count_refreshes_on_load_and_source_changes` 加断言钉住该路径；反向去掉 `loadSources();loadNodes()` 时该用例红（实测 FAIL），恢复后绿。改后三条门禁连跑 3 次全绿：854/854（66.813s / 66.651s / 67.213s，OK）、ui-audit 52 pass / 0 warn / 0 fail、contrast 42/42 过 4.5:1。README 节点页计数段同步写明恢复历史也重取来源/历史/节点。
- 审批/危险区：未触及；回滚 `git revert <commit>` 即可。
- 分支：`fix/pr-a-panel-cleanup`（从 `origin/master` `a11604c` 切出，只推 `origin`）。
- PR：<https://github.com/guicaiyue/mihomo-pool/pull/135>（分支 `fix/pr-a-panel-cleanup`，base `master` `a11604c`，实现提交 `65056b6`，退回修复提交 `fae0de8`）。
- 交棒：回执 events 块（type=`mihomopool.check`，附 branch、head sha、PR 链接、plan 路径）。
