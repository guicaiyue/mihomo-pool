# 端口条目成员多选：鼠标点选不更新计数与保存集合

> 分支 `fix/item-186-members-click`（从 master `e52e29f` 切出）。
> 只推 origin，不碰 upstream；不动 NAS、不碰生产。

## 加载记录

- `mihomopool-dev`
- `pipeline-dev`
- `leader`
- `neat-freak`（交棒前加载）

## 现场与根因

隔离版新建 chain 条目时，在「成员节点（可多选）」用鼠标点选节点，DOM 的
`selectedOptions` 已含该节点，但面板计数仍为 0，保存报「至少选一个成员节点」；
在筛选框输入节点名回车（`selectVisibleMembers()`）后计数才更新、保存成功。

根因：`#pe-members` 没有 `change`/`input` 监听；`PE_SELECTED` 只在
`selectVisibleMembers()`、编辑回填 `setMemberSelection()` 和重置时更新。
`savePortEntry()` 又只从 `PE_SELECTED` 取成员，于是鼠标点选结果被丢掉。

## 基线（改前实测，master `e52e29f`）

- `tests/run_all.py` → `824/824 passed`（0 skipped）
- `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`
- `node tools/contrast-check.mjs` → `42/42 过 4.5:1`
- `index.html` 中 `#pe-members` 标签无 `onchange` 监听；`PE_SELECTED` 的写入点只有
  `selectVisibleMembers()` / `resetMemberSelection()` / `setMemberSelection()`。

## 方案

1. 在 `index.html` 的 `#pe-members` 上接 `onchange="syncMemberSelection()"`。
2. 新增 `syncMemberSelection()`：从 `#pe-members` 的 `selectedOptions` 重建
   `PE_SELECTED`（只保留仍在 `PORT_NODES` 里的节点名），并即时刷新
   「已选 N 个」计数；计数更新抽成 `renderMemberCount()`，`renderMemberOptions()`
   复用它，筛选/回填/回车全选的行为保持不变。
3. 保存仍走 `PE_SELECTED`，与 `PORT_NODES` 过滤后提交；不依赖浏览器 `select.value`，
   避免回填与筛选场景的歧义。
4. 补 `tools/panel-members-smoke.mjs` 真跑页面脚本：鼠标 change 同步计数与保存集合、
   取消点选同步、编辑回填、筛选回车全选保留、random / sticky / chain(via) 的新建与
   编辑保存请求体；并在 `tests/test_panel_js.py` 加静态接线断言与冒烟执行用例。
5. 先加用例真跑到红，再改实现转绿；门禁三条并跑，界面交互冒烟连跑 >=3 次。

## todo

- [x] 新增 `tools/panel-members-smoke.mjs` 与 `tests/test_panel_js.py` 用例，改前先红
- [x] `index.html`：#pe-members 接 change 监听，同步 PE_SELECTED 与计数
- [x] 覆盖 random / sticky / chain(via) 新建与编辑、取消点选、编辑回填、筛选回车
- [x] 门禁三条并跑全绿；面板冒烟连跑 >=3 次全绿
- [x] README / plan 同步与工作区清理（neat-freak）
- [x] 推 origin 分支开 PR（base master），记录 PR 链接、提交 sha 与门禁实测

> 实现补充：筛选状态下 DOM 只含当前可见选项，`syncMemberSelection()` 只同步可见行的
> 选中状态，被筛掉但已选的成员保留；筛选框回车 `selectVisibleMembers()` 行为不变。

## 结果（2026-12-15）

- 改前新用例红：`panel-members-smoke.mjs` 断言 `#pe-members 缺 onchange 监听`
  （`TestPortEntryMemberSelectionWiring` 2 条 + 冒烟执行 1 条同时红）。
- 改后新用例绿；`panel-members-smoke.mjs` 连跑 3 次均 `panel-members-smoke: OK`
  （覆盖 random/sticky/chain 新建、编辑回填、取消点选、筛选下点选保留隐藏选择、
  筛选回车全选、chain via）。
- 门禁三条并跑：
  - `tests/run_all.py` → `827/827 passed`（改前 824，新增 3 条）
  - `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`
  - `node tools/contrast-check.mjs` → `42/42 过 4.5:1`
- 未改 CSS / 后端 / 配置 / 生产；README 无成员多选行为描述，无需改口。
- 分支 `fix/item-186-members-click` 已推 origin；PR：https://github.com/guicaiyue/mihomo-pool/pull/129

## 验收

- 鼠标点选/取消节点后「已选 N 个」即时变化；保存请求的 `members` 与 DOM 选中集合一致。
- 编辑回填仍正确显示已选成员与 chain `via`；筛选回车全选当前结果仍只增不减已有选择。
- 旧实现（无 change 监听）跑新用例如期变红；门禁三条与面板冒烟连跑 >=3 次全绿。
