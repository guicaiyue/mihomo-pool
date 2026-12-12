# item 52：门限提示、来源页「存活」列、`/api/v1/pick` 的参数口径

分支 `guicaiyue/panel-maxms-wording`，base `origin/master` = `2aaafb2`（item 51 已合并）。

## 现象（只读核对 base + 线上 8006）

设置页写着「门限 max_ms（延迟上限；pick 与端口条目的存活统计只认 ≤ 该值的节点）」，
但 v2 的实现里这两件事都不成立：

| 说法 | 实际 |
|---|---|
| pick 只认门限 | `pick()` 收下 `keywords`/`max_ms` 一个都不看；`/api/v1/pick` 仍把它们从 query 解析后传进去 |
| 端口条目存活统计只认门限 | `_entry_plan()` 不按延迟筛成员（item 43/47 的既定设计）；`port_entries_view().alive` 只数「成员里有整数延迟」 |
| 「存活」= 可用 | `sources_view().alive_count` 只数「有整数延迟」，不看门限 |
| `gate()` | 全仓库只有定义，没有调用方、没有路由 |

线上快照（2026-12-12，`GET /api/v1/sources` + `GET /api/v1/nodes?dedupe=0`）：
来源 `clash` `node_count=307`、`alive_count=62`；同一时刻 `max_ms=500` 下
`available: true` 的节点只有 **2** 个（`measured` 62、`usable` 2）。
来源页那一列抬头写「存活」，就是「可用 62」的误读源。

## 方案

1. **后端 `mihomo_mgr.py::Pool.sources_view()`**：每来源给三个数，口径各写各的：
   - `measured_count`：拿到整数延迟的节点数（测速超时记 `"x"`，不算）；
   - `usable_count`：其中**未停用且 `delay_ms <= max_ms`** 的节点数（与节点页「可用」列同一判据）；
   - `alive_count`：保留为 `measured_count` 的老名字（值不变，兼容老调用方），**不当可用读**。
2. **面板来源页**：原来的「存活」一列拆成「测出延迟」+「门限内可用」两列，
   行渲染抽成 `sourceDelayCells(s, maxMs)` / `sourceRowHtml(s, maxMs)`；
   两列各自带 `title` 写清口径与门限的关系，表下一行 `sourcesHint(maxMs)` 再写一遍
   「两列都不是『这个来源现在能不能用』的结论」。表头 `<th>` 也带 `title`。
3. **设置页门限提示**：文案抽成 `maxMsHint()`（`refresh()` 里渲染到 `#s-max-hint`），
   只写实现事实——门限只管「可用」判据（节点页「可用」列 / 只看可用）、自动链式取路
   （`resolve_path()`，中转本身也要 ≤ 门限）、链式推荐默认目标延迟（`suggest_chains()`
   的 `target_ms`）；端口条目成员由你选的节点决定、不看门限；「有测速数值」≠「可用」。
   说明区同步改掉「pick 与存活统计都会避开超时节点」那句。
4. **`/api/v1/pick`**：`keywords` / `max_ms` 从路由解析与 `pick()` 签名里删掉；
   传了就**明确 400**（错误里指路 `/api/v1/nodes`），不悄悄忽略——老客户端传
   `max_ms=200` 拿到 1500ms 的节点比报错更难查。`/api/v1/assign` 同一口径。
   死代码 `gate()` 删除（v1「按关键词+门限筛节点」的遗留，没人调用）。
5. **门禁用例**（`tests/test_panel_js.py::TestSourcePageText`）：沿用 node 子进程，
   抽出 `maxMsHint` / `sourceDelayCells` / `sourceRowHtml` / `sourcesHint` 跑假数据：
   `{node_count:307, measured_count:64, usable_count:2} + max_ms=500` 必须渲染成
   「64 / 2」两个数、**不出现**「存活 64」「可用 64」；老响应缺 `usable_count` 时可用列显示「—」。
   静态断言表头六列（来源/节点/测出延迟/门限内可用/订阅地址/动作）与 colspan=6，
   并钉住 `refresh()` / `loadSources()` 真的调了这两个函数。
   `/api/v1/pick` 的参数行为在 `tests/test_api.py`：`keywords`/`max_ms` → 400、
   `assign` 同口径、`pick()` 签名只剩 `key/port`、`Pool` 上不再有 `gate`。

## 明确不做

- 不改 `_entry_plan()` 的成员筛选（手写条目不看门限，item 43/47 的既定设计）；
- 不动 `status` 的 `cache_*` 与 `last_auto_test.usable` 口径（item 50/51 刚合完）；
- 只改文案/命名与死代码，不改任何取路或出站行为。

## 红线自查

- `runtime/`、`configs/`、`bin/`、`.env`、`.local/` 没进提交；
- 面板样式：没有新增颜色/圆角/字号字重，390 窄屏用 `.tbl` 既有的横滚（不裁列、不换行撑行高）；
- `panel_version()` 未动。

## 门禁

`.venv/bin/python tests/run_all.py` · `node tools/ui-audit.mjs` · `node tools/contrast-check.mjs`
（三条都 exit 0，输出见 PR 描述）；390 用无头 Chrome 在 390px iframe 里量过：页面无横向溢出
（`body.scrollWidth == 390`、非表格元素溢出 0 处），来源表按设计在 `.tbl` 内横滚。
