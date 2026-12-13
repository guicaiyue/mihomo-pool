# 自动重启这条路上，四件事以前只有日志知道

前面十几轮修的是「用户按了按钮，回执说了假话」（重载、测通、保存、连接对话框、
API 示例命令……）。这一轮是**没人按按钮**的那条路：内核自己退出，面板自己把它拉回来。

`_supervise()` 每 5 秒探一次控制口，探不到就 `ensure_running()` + 重新载入
`runtime/config.yaml`，并把 `runtime_ok` 置回 True。日志里留下的是：

```
core lost: 内核未运行（127.0.0.1:9095 连不上）
core restart failed (3): mihomo 启动即退出(code=1)；40s 后重试
core restarted: mihomo pid=12345，已重新载入 config.yaml
```

而面板上（`/api/v1/status` 的 `last_error` + 那张「运行状态」卡）只有：

```
内核已退出·自动重启中
```

## 四件事

| 问题 | 以前谁答得出 | 后果 |
|---|---|---|
| 已经连续失败几次？ | 只有 `runtime/service.log` | 「正在好转」和「一直在失败」在卡上一模一样 |
| 为什么起不来？ | 只有日志 | 用户唯一能做的就是重启容器，而原因（二进制不在 / 配置起不来 / 口被占）本来就在手上 |
| 多久之后再试？ | 只有日志 | 会以为它卡住了，于是手去点重载 |
| 拉起来之后那些端口还在不在？ | **没人答** | 重启把全部 listener 拆了重建；口在这几秒里被抢走时内核照样回 204，只在 `runtime/mihomo.log` 打一行 `listen err`（见 `host_port_busy`），那条口根本没有 listener，而 `runtime_ok` 已经是 true |

第四件还有一个孪生兄弟：**开机那次 `reload`**。`startup()` 本来就调 `reload()`，而
`reload()` 从 item 53 起就在回执里带 `listeners` / `listener_problems`——`startup()`
拿到就扔了。开机是**每次上线**都会发生的那次重建，证据生成完就没了。

## 改法

`Pool.core_health`（一个 dict，进程内）：

```python
{"restarts": 0, "last_restart_ts": None,
 "failures": 0, "last_fail": "", "last_fail_ts": None,
 "listeners": None, "listeners_ts": None, "check_kind": "", "check_error": ""}
```

- `_supervise()` 失败路径：`failures` / `last_fail` / `last_fail_ts` 都记上；
  成功路径：`restarts` +1、`last_restart_ts`、`failures` 清零。
- 成功路径**出锁之后**逐口去问「这个口上是谁在应答」（`_listeners_report`，与
  `reload` 同一把尺），结果进 `core_health`。端口清单在锁内用 `_entry_plan()` 取
  （与 `reload` 同一个取法），取不到就当「没有要核的口」而不是把重启判失败。
- `startup()` 把 `reload()` 的回执交给 `_record_startup_check()`，`check_kind: startup`。
- `status.core_health`（`core_health_view()`）：三件事都带「什么时候」，
  给不出时点是 `null`，绝不写 0。

### 「确认是本池在应答」是单独一个数（item 134 / 135）

`listeners_count` 数的是**全部**条目口。面板以前写「N 个口都还是本池在应答」，
把没查到（`state=None`）的口也算进了「答上来了」——3 个口里 1 个没查到，那句话
说的是「3 个口都…」（item 134）。

item 135 补的是同一族里更隐蔽的一个：`LISTENER_UNKNOWN`——`listener_answer()` 在
**连上不回话 / 超时 / 回的字节不认识**时给的状态，服务端自己的注释写着「判不了，
不据此报警」。旧口径（「`state` 既不是 `foreign`/`none`，也不是 `None`」）正好把它
落在「确认」里：实测 3 个口 ok + unknown + none → `listeners_ok=2`，面板说
「**2 个口确认是本池在应答**」，其中一个是根本判不出来的。

现在 `core_health_view()` 给两个互相独立的数：

- `listeners_ok`：口径 = `items` 里 `state == "ok"` 的口数（**只数 ok**）；
- `listener_unknown`：`state == "unknown"`（判不了：连上不回话 / 超时）的**口号
  列表**，没有就是 `[]`；
- 两者在 `items is None`（没核对成）时都是 `None`，不是 0 / 空数组。

`listeners_count` / `listener_problems` / `listener_unchecked` 语义都不动。
「确认」「没查到」（`listener_unchecked`）「判不了」（`listener_unknown`）是三类，
面板必须分开说、谁也不许并进确认数。

面板 `runCardTitle()` 只照抄 `listeners_ok` / `listener_unknown`，**不在本地拿
`listeners_count` 去减再算一遍**（同一件事两处算，迟早互相打脸）。边界各一句、互不混：

- `X>0`：`X 个口确认是本池在应答`，后面分开挂
  `另有 M 个口没查到（不算核对过）` / `另有 K 个口判不了（连上不回话 / 超时，不算确认）`；
- `X===0` 且 `M`、`K` 有其一大于 0：`这一轮一个口都没核到：M 个口没查到、K 个口判不了
  （连上不回话 / 超时）`——冒号后面平铺着接，不把整句再套一层括号（item 139 前是
  `…没核到（K 个口判不了（…））`，同一句两层括号）；也没写「0 个口都…」/「0 个口确认」；
- `X===0` 且 `M===K===0`：`没有端口条目，没什么可核对的`；
- 有确凿问题口（`listener_problems`）时仍先点名问题口，这是那次核对的结论。

老服务端没有 `listeners_ok` 时，面板说「没给确认口数，几个口确认了不知道」；
没有 `listener_unknown` 时，只说这一类「这个服务端没给」，并明说那几个确认里有
没有判不了的口面板不知道——既不印 `undefined`，也不退回去自己算，更不把剩下的口
推成「确认」。

三条边界（都是以前踩过的）：

1. **`listeners is None` = 没核对**，不是「查过、没问题」。所以
   `listener_problems` 在没核对时是 `None`、不是 `[]`——空数组读起来恰恰是「全绿」。
2. **探测失败不许把内核重启判成失败**：`_listeners_report` 抛异常时记
   `check_error`，`restarts` 照常 +1（重启确实成功了）。
3. **没有条目就不假装核对过**：`ports` 为空时不记 `checked: true`。

面板那边（`runCardText` / `runCardTitle`）只照抄 `core_health`，不自己推断次数与
结论。卡上那行说「此刻为什么没在跑（失败几次、原因、多久后重试）」；`title` 里补
「自动拉起过几次 + 拉起之后逐口核对的结果」，并且明说**那是那次核对的结论，
此刻的状态看「端口」页**——端口页/条目卡本来就是实时探测的，历史证据不许冒充它。

## 门禁

- `tests/test_mgr.py::TestCoreSupervision`：失败原因/次数/退避、成功清零、
  真 socket 逐口核对（本池 22101 / 别人的服务 22102 / 没人听 22103）、
  探测抛错时不算核对、开机回执、老回执形状、新池不许给 0 秒；`listeners_ok` 的
  口径（**只数 ok**、有一个没查到 = 口数-1 且进 `listener_unchecked`、有一个判不了 =
  不进确认数且进 `listener_unknown`、没核对成 / 没有条目时两者都是 `None`）。
- `tests/test_panel_js.py::TestCoreStateCard`：真跑 `runCardText` / `runCardTitle`，
  含老服务端（没有 `core_health` / 没有 `listeners_ok` / 没有 `listener_unknown`）、
  时点给不出、什么都没发生（title 留空）、确认口数的边界（X>0/M>0、X=0/M>0、
  ok+unknown+none 不许说「2 个口确认」、X=0/K>0、0 条目），以及接线断言
  （refresh 里不许再写一份卡片文案）。
- 变异各自红：失败原因不记 / 成功不核对 / 探测失败当全绿 / 没核对给空数组 /
  开机回执照旧丢 / 面板回到一句「自动重启中」 / 有问题也说全绿 / 不知道写成 0 秒前；
  item 134 两处：面板改回 `listeners_count` + `||0` / 服务端把 `state=None`
  也算进 `listeners_ok`；item 135 两处：**服务端把 `LISTENER_UNKNOWN` 也算进
  `listeners_ok`** / **面板把 `listener_unknown` 并进确认数（或干脆不提它）**——
  各自都要红。
