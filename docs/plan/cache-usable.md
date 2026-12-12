# item 51：概览页「缓存」卡的两个口径（cache_usable / cache_measured）

> 后续（2026-12-13）：这张卡上还剩下两件事，已由 `docs/plan/cache-age.md` 处理——
> ① 三个数都改成只数当前节点名单里的节点（`cache_fresh` 不再是 `len(_visible_delays())`，
> 对不上名单的进 `cache_stale`；以前会出现「4/2 可用」）；② 新增 `cache_ts` / `cache_age_s`，
> 面板副行写明「N 分钟前测的」。本文下面是当时（item 51）的记录，口径以新文档为准。

分支 `guicaiyue/cache-usable`，base `origin/master` = `6fed400`（item 50 已合并）。

## 现象

概览页「门限内可用（缓存）」读 `status.cache_fresh = len(self._visible_delays())`，
数的是**缓存里有延迟记录的节点数**（含测速超时记的 `"x"`）。线上快照
`runtime/last_delays.json`：301 个键、其中 237 个是 `"x"`、64 个有数值、真正 ≤ 500ms 的只有 2。
它和刚修好的「上次 22:40:10 · 2/301 可用 / 64 个测出数值」并排显示成 `301`，两张卡互相打脸。

## 基线（改之前量）

| 项 | 值 |
|---|---|
| `status.cache_fresh`（线上缓存） | 301 |
| 缓存里有数值的记录数 | 64 |
| 其中 `delay_ms <= 500` 且未停用 | 2 |
| 门禁基线 | `272/272 passed` · `ui-audit 52 pass / 0 fail` · `contrast 42/42` |

## 方案

1. **后端 `mihomo_mgr.py::Pool.status()`**：复用 item 50 的 `auto_test_counts()`，
   对 `_visible_delays()` 拆两个口径：
   - `cache_measured`：缓存里**拿到数值**的节点数（`"x"`/`None` 不算）→ 线上 64；
   - `cache_usable`：其中**未停用且 `delay_ms <= max_ms`** 的 → 线上 2；
   - `cache_fresh`：保留原义（`len(_visible_delays())`）只做兼容，面板不再读它。
2. **面板 `index.html`**：新增 `cacheCardText(st)`（纯函数，与 `autoCardText` 同构）与
   `cardLine(t)`（把 `{html, sub}` 拼成卡片正文，两个卡共用）。
   正文 `2/301 可用（缓存）`、副行 `64 个有测速记录`（分母是 `node_count`，与「上次测速」卡一致）；
   `title` 写「来自缓存的测速结果，可能已过期；点『立即测速』刷新」。`refresh()` 改调 `renderCacheCard(s)`。
3. **门禁用例 `tests/test_panel_js.py`**：新增 `TestPanelCardText`——沿用 node 子进程，
   从 `index.html` 里按函数名抽出 `esc` / `cardLine` / `autoCardText` / `cacheCardText`
   （花括号配平，不是正则截断），拼一个驱动脚本跑断言；没有 node 时按现有惯例 skip。
4. **README**：状态字段表补 `cache_measured` / `cache_usable`。

## todo

- [x] 新分支从 `origin/master`（`6fed400`）开，量基线（272/272、52/0、42/42）
- [x] 先写红用例：`test_status_separates_cache_usable_from_measured`（后端）、`TestPanelCardText`（面板）
- [x] 后端 `status()` 拆 `cache_measured` / `cache_usable`，`cache_fresh` 保留
- [x] 面板 `cacheCardText` + `cardLine` + `renderCacheCard`，文案改成缓存口径
- [x] 用例转绿；三次变异各能红（文案改回「门限内可用」/ 换成 `cache_fresh` / 后端退回 measured）
- [x] 真数据核对：`runtime/last_delays.json` + `max_ms=500` → usable=2、measured=64
- [x] 390 窄屏（真 headless Chrome，iframe 390 CSS px）不撑破 + 对比度 ≥ 4.5:1
- [x] README 状态字段表补两个名
- [x] 三条门禁全绿，开 PR（不合并）

## 落地时的两处调整（相对原方案）

1. **「（缓存）」放在副行，没进主行**。390 窄屏实测：主行 30px 的 `2/301 可用` 已经正好占满
   256px 可用宽度，再塞「（缓存）」会 `scrollWidth 262 > clientWidth 256`（横向溢出 6px）。
   最终文案：主行 `2/301 可用`、副行 `缓存 · 64 个有测速记录`，卡片标题仍写「门限内可用（缓存）」，
   `title` 写「来自缓存的测速结果，可能已过期；点『立即测速』刷新」。
2. **副行的 301/64**：分母用 `node_count`（与「上次测速」卡一致），副行数的是 `cache_measured`。
   线上快照 `cache_measured=64`，所以真机是 `2/301 可用` + `缓存 · 64 个有测速记录`；
   任务里那句「副行 301 个有测速记录」对应的是假数据 payload（`cache_measured=301`）。

## 实测（本 worktree）

- 真数据：`cache_fresh=301`、`cache_measured=64`、`cache_usable=2`（`node_count=301`，`max_ms=500`）。
- 390 CSS px（headless Chrome 里套 390px iframe）：卡片 `left 84 → right 374`（视口 390），
  主行 `clientWidth=256 / scrollWidth=256`，无溢出；页面级 `scrollWidth=546` 在 `origin/master`
  上同样是 546（老问题，不是这轮引入）。
- 对比度（computed style 实测）：主行 `--ink` 16.80:1（亮）/ 16.13:1（暗），
  副行 `--ink-2` 6.64:1（亮）/ 8.79:1（暗）。
- 门禁：`276/276 passed`、`ui-audit 52 pass / 0 fail`（连跑 3 次）、`contrast 42/42`（连跑 3 次）。

## 边界

- 不碰链式条目段（`_chain_*` / via / dialer-proxy）与 `country_zones` 相关代码。
- 不动生产：不 restart、不改 `.env` / `runtime/*`、不部署。
