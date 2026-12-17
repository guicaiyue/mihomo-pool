# item 210 退回修复：来源合并 / 启动自愈 / 导入事务 / 诚实计数

## 加载记录

- mihomopool-dev → pipeline-dev → leader（分析前）→ neat-freak（交棒前）

## 基线（2026-12-17，master d8b73d6）

- 单测：`.venv/bin/python tests/run_all.py` → 912/912 passed，OK
- 面板自查：`node tools/ui-audit.mjs` → 52 pass / 0 warn / 0 fail，OK
- 对比度：`node tools/contrast-check.mjs` → 42/42 过 4.5:1
- 节点页 smoke：`node tools/panel-nodes-smoke.mjs` → OK，`共 2 行 · 3 个节点`

## 方案

1. `mihomo_mgr.py`：
   - 抽出纯合并构建（按现有 `rebuild_source()` 规则生成 `source.yaml` 文本与统计），`rebuild_source()` 继续负责落盘与 meta 更新。
   - 新增来源事务快照/回滚：`sources` 内存、来源文件、`sources.json`、`source.yaml`、`source_meta`（内存+盘）、`source_groups`、`runtime/config.yaml`。
   - `add_source(merge=True)` 失败整体回滚；新增 `add_source_and_reload` 供导入接口在 reload 失败时整体回滚。
   - `startup()` 增加自愈核对：启用且可读来源的合并结果与现有 `source.yaml` 不一致才重建并 reload；一致不重写/不改 `imported_at`；启用来源 missing/unreadable 时跳过覆盖并记日志；重建或 reload 失败回滚旧 `source.yaml`/`source_meta`/旧运行配置并保服务。
   - `refresh_url_sources` 失败回滚补落盘 `sources.json`、恢复 `source_meta` 盘上记录、`source_groups`、旧运行配置。
   - `sources_view()` 顶层增加 `runtime_node_count` / `merged_total` / `count_diff`，让来源合计与运行时差异可查。
2. `server.py`：导入类路由（`import_url` / `import_path` / `history/restore`）走 `add_source_and_reload` 事务；`/api/v1/nodes` 回执带运行时实际 `node_count`。
3. `index.html`：节点页总节点数改用运行时实际数；与来源页「进配置」合计不一致时明确写出差异，缺字段/失败/空值保持诚实（不写 0）。
4. 测试与文档：`tests/test_mgr.py`、`test_api.py`、`test_panel_js.py`、`tools/panel-nodes-smoke.mjs`、`docs/API_CONTRACT.md`、`tests/fixtures/api_contract_snapshot.json`、`README.md`。

## todo

- [x] 新用例先复现生产形态（旧实现必红）：两来源 + 旧 source.yaml 子集 → startup 自愈
- [x] startup 一致不重写；missing/unreadable 不覆盖；reload 失败回滚旧配置可加载
- [x] add_source 新增/更新时 rebuild 抛错全回滚无幽灵，随后正常导入成功
- [x] 导入接口 reload 失败整体回滚；refresh 失败后磁盘 sources.json 与内存/文件/source.yaml 一致
- [x] 节点页计数用运行时实际数、不一致明确显示差异、缺字段/空/未知不写 0
- [x] 三条门禁现跑全绿 0 skip + panel smoke，界面回归连跑 3 次
- [x] 反向验证新测试在旧实现上会红
- [x] 文档/契约/快照同步，清理工作区，交检查

## 验证结果（2026-12-17，分支 fix/item-210-source-consistency）

- 单测：`.venv/bin/python tests/run_all.py` → 919/919 passed，OK（基线 912，新增 7 条）
- 面板自查：`node tools/ui-audit.mjs` → 52 pass / 0 warn / 0 fail
- 对比度：`node tools/contrast-check.mjs` → 42/42 过 4.5:1
- 节点页 smoke：`node tools/panel-nodes-smoke.mjs` → OK，`共 2 行 · 3 个节点`
- 界面回归：`tests.test_panel_js` + `panel-nodes-smoke.mjs` 连跑 3 次全绿
- 反向验证：把本轮测试复制到旧 master（d8b73d6）工作树运行——`TestSourceConsistency` 5 条全红
  （4 FAIL + 1 ERROR）、两条导入接口回滚用例全红、`panel-nodes-smoke` 红（旧面板把缺失来源合计
  显示成未知而不是运行时数，且无法展示 298 vs 23 差异）；新实现全部转绿。
