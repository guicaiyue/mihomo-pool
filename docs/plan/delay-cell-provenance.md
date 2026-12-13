# 延迟格的绿/红与合并行的延迟：一个数的来源必须和判据的来源是同一批别名

2026-12-13（item 84）。上一轮（item 83, `docs/plan/age-text-one-source.md`）删掉了面板里
两份「可用性判据的第二实现」——`availCell` 的字段拼装与「只看可用」的兜底重算。这一轮
是同一个病在**同一页的另一个格子**上，以及它背后服务端的一处数据来源问题。

## 一、延迟格的绿/红：服务端判据的第三份实现

`node_availability()` 是唯一判据（未停用、延迟存在且 ≤ 门限 → `ok` / `timeout` /
`untested` / `disabled`），`nodes_view()` 每行都带 `availability`。但节点页「延迟」列的
颜色一直是面板自己算的：

```js
else{dcls=n.delay_ms<=max?'d-ok':'d-bad';dtxt=n.delay_ms+'ms'}
```

这就是同一条规则的第二份实现（口径比服务端松：不看 `tested`，也不看 `disabled`），而且
它读的是面板手里那份 `STATUS.settings.max_ms`。**最要命的是它和服务端会在同一行上打脸**，
见下一节。

修法：新增纯函数 `delayCellHtml(n)`，绿/红只照抄 `n.availability`，数字（`delay_ms`）照给：

| availability | 延迟格 | 说明 |
| --- | --- | --- |
| `ok` | 绿 + `900ms` | 服务端说未停用且延迟在门限内 |
| `timeout` | 红 + `900ms`（没有数字时写「超时」） | 服务端说超时或超门限 |
| `untested` | 灰 + 「未测」 | 这一轮还没测过 |
| `disabled` | 灰 + 「已禁用」 | 停用节点不参与测速与选路 |
| 没有这个字段 | 灰 + 数字 | 判不了就不上色：**颜色本身就是一句结论** |

## 二、合并行的延迟：停用别名的旧数被算成了整行的延迟

同一出口 IP 的多个节点名合并成一行（`_merge_rows`）。原来：

```python
ordered = sorted(group, key=lambda r: (self._delay_rank(r), r["disabled"], name))
delays  = [r["delay_ms"] for r in group if isinstance(r["delay_ms"], int)]
"tested": any(r["tested"] for r in group)
```

延迟取「组内最优」，**包括已停用的别名**。而停用节点早就不在测速名单里
（`refresh_delays()` 测的是 `node_list`，停用的名字不在其中），它手里那个延迟是
**停用之前**测到的，之后再也不会更新。可用性判据则要求「组里有未停用且达标的行」。
两者来源不同，于是同一个 IP 可以写出自相矛盾的一行：

```
fast-off(100ms, 已停用) + slow-on(900ms, 启用)  →  合并行 delay_ms=100、availability=timeout
→ 面板「延迟」格绿色 100ms，右边「可用」列写「超时」（门限 500ms）
```

修法：延迟、代表名、`tested` 三者都只从**启用的**别名里取（整组都停用时退回组内最优，
那时可用性写 `disabled`，面板那一格写「已禁用」）。

```python
ordered = sorted(group, key=lambda r: (bool(r["disabled"]), self._delay_rank(r), name))
live    = [r for r in group if not r["disabled"]] or list(group)
delays  = [r["delay_ms"] for r in live if isinstance(r["delay_ms"], int)]
"tested": any(r["tested"] for r in live)
```

顺带解决代表名：原来延迟优先，快的停用别名会当上整行的名字、却不带「已禁用」标记
（`test_dedupe_prefers_enabled_alias_when_delay_is_tied` 只在延迟相同时才拦住它）。

## 三、用例：两处实现只能靠「同一行」钉在一起

- `tests/test_mgr.py::TestNodesView`（4 条）：合并行不借停用别名的延迟 / 启用的别名没测过时
  不借 / 全停用时仍给旧数 / 代表名取启用的那个。
- `tests/test_panel_js.py::TestPanelDoesNotRejudgeTheServer`（2 条新增）：
  - `test_delay_cell_colour_is_the_servers_verdict`：直接跑面板里真正的 `delayCellHtml`，
    五个状态逐个断言，重点是「没有判据时不上色」；
  - `test_one_row_never_contradicts_itself`：**喂服务端真会产生的行**（`nodes_view()` 的
    合并逻辑），渲染面板真正在跑的 `delayCellHtml` + `availCell`，断言同一行里两个格子
    不打架，并写死「合并行的延迟是启用别名的 900ms、代表名不是停用别名」。一条用例同时
    钉住两个实现——这是跨语言（Python 产生数据、JS 渲染）唯一能保证两边同源的办法。
- 静态断言：`${delayCellHtml(n)}` 必须出现在行模板里，且 `n.delay_ms<=max` 不许回来。

变异验证 9 处各自红（服务端 4、面板 5），见 PR 描述。

## 工具教训（这轮又踩了一次）

1. **又一次踩到过期的 `.pyc`**：上一轮刚记过，这轮用「改源码 → 跑用例 → 改回去」的
   变异脚本时还是撞上了——第三次变异把排序键改回旧写法、跑完立刻改回原样，restore 与
   mutation 落在同一秒，`(mtime 秒, size)` 校验认为缓存有效，然后**正经用例读到的是变异体**：
   `_merge_rows` 明明写着「启用优先」，实测 `names[0]` 却是停用的别名。判据：源码与运行
   结果对不上时先 `find . -name __pycache__ -prune -exec rm -rf {} +`，再 `python -B`。
   变异脚本本身改成每次运行前清缓存 + `PYTHONDONTWRITEBYTECODE=1`。
2. 跨语言钉同一件事时，别只断言「两边各自的文案」——要**拿一边的输出喂另一边**。这轮的
   `test_one_row_never_contradicts_itself` 就是 `nodes_view()` 的行 → `delayCellHtml`/
   `availCell`，服务端单独改回旧写法也会红（变异验证里两次命中）。
