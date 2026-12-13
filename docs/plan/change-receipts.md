# 每一次「改一下」，回执都要说这一轮重建 listener 的结果

item 90 · 2026-12-13

## 现象：证据都在回执里，只有一处读它

面板上每一次「改一下」都会把**全部 listener 拆了重建**：

| 动作 | 接口 | 回执里带着什么 |
| --- | --- | --- |
| 导入订阅 / 恢复历史 / 启停来源 / 启停节点 / 重载 | `config/import_url`、`history/restore`、`sources/toggle`、`nodes/bulk`、`reload` | `reload()`：`skipped_entries` + `listeners`（每个口上是谁在应答） |
| 存 / 启停 / 删端口条目、分区同步 | `portentries/*`、`zones/sync` | `apply_port_entries()`：`skipped_entries` + `applied`/`reason`（这一轮到底下发没下发） |

但只有「重载」按钮那一句话用了它们（item 69 修的）。其余十处 toast 只说
「已启用 / 已保存 / 已删除来源」，于是下面这条链在面板上一个字都看不到：

> 停掉一个来源 → 某条端口条目的成员全没了 → 这一轮这条 listener **根本不生成**
> → 客户端连那个口直接连不上，而面板只留下「已停用来源」四个字。

同一条线上还有三处，都是「回执说成了，但说的不是这一轮实际做成的事」：

1. **测速**：`POST /api/v1/nodes/test` 的 `count` 是 `len(delays)`——**有键的节点数**，
   测速超时也在里面（值记成 `"x"`）。面板把它写成「测速完成，成功 301 个」，而
   2026-12-12 的线上快照是 total=301 / measured=64 / usable=2。
   概览卡（item 50/51）早就把三个口径拆开了，这个按钮还停在旧口径上。
2. **订阅刷新**：订阅拉下来了、重载却失败时，服务端回 `ok:false` + `error`（HTTP 仍是
   200），面板只看 `results` 数组，于是说「刷新完成，2 个来源」——而运行中的配置与
   listener 还是上一版。
3. **保存设置**：三个分区设置任一变，`update_settings` 会当场重算自动端口条目
   （开/关开关 = 建/删 listener、改阈值 = 当场改成员），而 `sync_country_zones()` 的
   返回值被直接丢掉：**打开 `country_zones` 却一个分区都没建起来，长得和成功一模一样**。

## 改法

### 面板：一个渲染器，不再各写一份

```js
changeSkipped(rec)          // skipped_entries 里除「已停用」之外的真失败
changeListenerProblems(rec) // listeners 里 foreign / none（unknown 与没查不报警）
changeNotApplied(rec)       // applied===false → reason（条目存下了，但这一轮没下发）
changeToastText(label,rec)  // 动作自己那句话 + 这一轮重建的结果
changeToastBad(rec)         // 有上面任一件事 → toast 标红
```

接上 13 个动作：`doReload`（原样保留自己的口径）、`impUrl`、`impPath`、`restore`、
`toggleSource`、`removeSource`、`bulkToggle`、`toggleNode`、`syncZones`、`savePortEntry`、
`toggleEntry`、`removeEntry`、`saveSettings`。三条边界保持不变：

- **「已停用」不是失败**（用户的选择），不报警；
- **只有 `foreign` / `none` 算故障**，`unknown` 与没查（`state: null`，预算用完）一律
  不报警——内核重建 listener 那几秒天天超时；
- 回执里**没有** `listeners` 这一项（`apply_port_entries` 的回执）时，不许替它下结论。

顺带：不完整的回执不再说「完成」——

- 订阅刷新 / 分区同步看 `ok:false`，红字说失败原因（HTTP 仍 200，只能看字段）；
- 链式「建几条、救不回几条」带上第一条失败原因，失败就标红；
- 测速照抄服务端的 `measured` / `usable` / `max_ms`，面板不再自己数。

### 服务端：把「顺带做的那步」一起回

- `Pool.last_test_counts()`：`{total, measured, usable, max_ms, delays_ts, delays_age_s}`，
  与概览卡共用 `auto_test_counts()`——同一个数两处算，两处必须是同一个函数。
- `Pool.update_settings_with_report(patch)` → `{"settings": …, "zone_sync": …}`；
  `update_settings()` 保留老契约（只回设置，调用方不受影响）。**没动分区设置时
  `zone_sync` 是 `None`**，不是「同步了 0 个国家」。
- 路由 `/api/v1/settings` 的 POST 回执多了 `zone_sync`；`/api/v1/nodes/test` 多了
  `total` / `measured` / `usable` / `max_ms`（`count` 保留，且不再被当成「成功数」）。

## 门禁

- `tests/test_panel_js.py::TestChangeReceipts`：node 真跑渲染器（干净回执原样、停用不报警、
  没生成带端口与原因、没下发说清后果、foreign/none 分开说、unknown 不报警、三件事一起来），
  再按函数逐个断言接线（13 个动作都必须把回执交给渲染器并标红），并钉住 `ok:false`、
  `zone_sync`、`measured/usable` 三条，以及「旧的一句话 toast 不许留」。
- `tests/test_mgr.py::TestAutoTestMetric::test_receipt_counts_are_the_same_rule_as_the_overview_card`：
  measured/usable 与 `auto_test_counts` 逐值相等、名单外的旧缓存名不算、不知道时刻给
  `None` 而不是 0。
- `tests/test_mgr.py::TestCountryZones::test_settings_report_*`：报告带同步回执、老契约不变、
  没动分区设置时是 `None`、同步抛异常时设置照样存下但回执说失败。
- `tests/test_api.py::TestApi::test_settings_save_carries_the_zone_sync_receipt` /
  `test_nodes_test_receipt_splits_measured_and_usable`：路由真的把这两个字段发出来。

门禁 543/543（+8）；**变异 10 处各自红**（渲染器吞掉 skipped / 吞掉 not-applied、
来源 toast 退回一句话、两处丢掉 `ok:false`、设置不读 `zone_sync`、测速退回「成功 N 个」、
`measured` 数成有键数、路由不发 counts、设置回执丢掉 zone_sync）。

## 记法

**「回执里有没有这个字段」和「有没有人读它」是两件事。** 这条线上前面十几轮修的都是
「服务端没说真话」，这一轮是反过来的：服务端把证据发出来了，十一个消费者各写一句话
把它扔掉。判「一族还剩几处」的问法是**按「用户按下哪个按钮」数**——每个会重建 listener
的动作都算一个，包括那三个看起来跟端口无关的（改设置、恢复历史、刷新订阅）。
