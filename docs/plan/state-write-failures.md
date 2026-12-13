# 写盘失败要有真话：内存改了、盘没改，回执和 status 都得说

item 101 · 2026-12-13

item 97 修的是「日志只增不减」；它标题里另外半句「盘满之后所有状态写盘都会失败，
而面板一个字不说」还挂着。这一轮只碰写侧：`_save_*`、回执、`status.state_write`、
面板的 toast 与横幅。读侧的 `state_errors`（item 91）和日志轮转（item 97）不动。

## 三种失败形态（改前）

| 形态 | 位置 | 以前的表现 |
|---|---|---|
| 吞掉 | `_save_disabled`、`_save_last_delays`、`_learn_cf_base`、`remove_source` 删文件 | `except OSError: pass`，回执照样说「已保存 / 已停用」；重启后改动没了，中间没人知道 |
| 抛出去 | `_save_port_entries`、`save_settings`、`_save_sources` | 只回一句 500。`update_settings_with_report` 是 `settings.update()` 之后才保存，抛出去时**内存已改、盘上没改**，不回滚也不说 |
| 没有横跨动作的记录 | `status` | 读侧有 `state_errors`、日志侧有 `logs.truncated`，写侧没有「上一次是什么文件、为什么、多久前」 |

盘满/目录只读不是「某一次保存偶然失败」：所有状态写盘会一起失败。用户只能靠某次
操作碰巧红了才知道，而每次上线都会重启容器——「只在内存里」的改动活得比一次部署还短。

## 选的策略：内存继续生效，回执明说只活到重启

三处会抛的保存点**不回滚内存**，统一在回执里说「只在内存里生效：重启后会退回上一份」。

理由：

- 用户点「停用 / 保存 / 启停来源」要的是**现在生效**；enable/disable 的既有语义更是
  内存里的改动算数、随后 reload。写盘失败只说明它活不过重启，不改变这次生效。
- 设置保存后面还跟着分区同步（会改绑定、建/删 listener），端口条目保存后面跟着
  `apply_port_entries()`；在这条链中间回滚，需要把设置、绑定、条目、listener 一起
  倒回去，任何一步再失败就会留下「内存一套、盘一套、内核第三套」。明说偏差比假装
  回滚可靠。
- 三处用的是同一个常量 `Pool.MEMORY_ONLY_CONSEQUENCE`，不是各写一段话；面板也只从
  回执的 `write.consequence` 取这句，不另拼。

## 一处记账

`Pool._note_state_write_failure(path, exc, consequence)` 是唯一记录点，记：

```json
{"file": "settings.json", "reason": "OSError: [Errno 28] No space left on device",
 "ts": 1797138188.36, "consequence": "只在内存里生效：重启后会退回上一份"}
```

同时 `self.log("state write failed: ...")` 往 `service.log` 打一行。每个 `_save_*` 只
通过 `_persist_state()` 调这个记录点，不各写一份。

`status.state_write`：

```json
{"failures": 2, "last": {"file": "port_entries.json", "reason": "...", "ts": 0,
  "consequence": "...", "age_s": 0}}
```

- `failures` 是**本进程**的计数，重启归零；
- `last` 是**本进程最后一次**失败；`last.age_s` 由服务端在 status 里算，面板不自己减时间；
- 给不出年龄时 `age_s` 是 `null`，绝不是 `0`（0 会被读成「刚失败的」）；
- `failures: 0, last: null` = 本进程一次都没失败过；对象没有这本账时 `failures: null`
  = 不知道，两者不混。

## 四处不再撒谎

| 动作 | 回执 |
|---|---|
| 节点停用 / 启用（含批量） | `saved` + `write`。内存改动照旧算数、照旧 reload；`saved:false` 时面板说「没写进盘」 |
| 端口条目保存 | `saved` + `write`；`applied` 仍说这一轮 listener 下发结果 |
| 设置保存 | `saved` + `write`；`zone_sync` 仍单独说分区同步 |
| 删来源 | `saved` + `write`（索引）+ `file_removed` / `file_reason` / `file_consequence`（来源文件）；文件删不掉说「盘上留下一个孤儿文件」 |
| `last_delays` 保存 | 没有用户动作，由 `status.state_write` 与横幅说；后果是「重启后要重新学」 |
| CF 域名基址学习 | 同上；后果是「重启后要重新学，下次启动会重新推导，可能换一个」 |

`_save_ipq` 也是同一类沉默写盘，顺手接到同一个记录点（后果「重启后要重新探测」）。

## 面板

- 顶部新增 `#state-write`，与 item 91 的 `#state-errors` **两条独立横幅**。文案固定为
  「上一次写盘没成功：<文件>（<原因>，<N> 前），后果：…」；年龄直接读
  `status.state_write.last.age_s`，`null` 写「时刻不明」。
- 每个动作的 toast 走 `actionToastText(label, 回执)`，三种话只在
  `writeReceiptText` 里生成：
  - 成功：`已保存 / 已停用…`；
  - 只在内存：`，但没写进盘（原因）；后果：只在内存里生效…`，标红；
  - 失败：`失败：原因；后果：这次改动没有确认生效，刷新后以服务端状态为准`，标红。
- 接线覆盖节点停用/批量、条目保存/启停/删除、设置保存、来源导入/启停/删除/刷新、
  恢复历史、分区同步、节点名保存。成功路径不显示横幅、不标红。

## 边界

本轮只覆盖 `_save_*` 的六个状态文件（disabled / last_delays / settings /
port_entries / sources / ipq）和 `local.json` 的学习写入。`runtime/config.yaml`、
`configs/source.yaml` 这类「内核正在读的产物」仍按原样抛错（它们不是状态记录，
回滚语义不同），不在本轮范围；它们失败时请求仍是 500，不会被说成成功。

## 门禁

三条命令都真跑（`.venv/bin/python tests/run_all.py`、`node tools/ui-audit.mjs`、
`node tools/contrast-check.mjs`）：

- `tests/run_all.py`：**652/652 passed，0 skipped**（rebase 到最新 master 后基线 632，新增 20 条），exit 0。
- `ui-audit.mjs`：**52 pass / 0 warn / 0 fail · 14 项检查域**，exit 0。
- `contrast-check.mjs`：**42/42 过 4.5:1**，exit 0。

新增用例：

- `tests/test_mgr.py::TestStateWriteFailures`（12 条）：停用、条目、设置、删来源
  （索引与文件两种失败）、`last_delays`、`_write_state_text` 原语、成功路径无假警报、
  `age_s=null`、从未失败 vs 不知道、六个 saver 都走一个记录点、status 带写侧记录。
- `tests/test_api.py::TestApi` 新增 5 条：停用 / 设置 / 条目 / 删来源路由把
  `saved` + `write` 带出去，status 有 `state_write` 槽位。
- `tests/test_panel_js.py::TestStateWriteTruth`（3 条）：node 真跑 `actionToastText`
  与 `stateWriteLine`，断言成功 / 只在内存 / 失败三种话不同、后两种带原因与后果；
  并钉接线（每个动作都传回执、两条横幅分开画、CSS 有写侧规则）。

### 五处变异（每处单独跑红，跑完复原）

| 变异 | 结果 |
|---|---|
| `_save_disabled` 改回 `pass` | `test_disabled_save_failure_is_in_the_receipt_not_swallowed` 红：`TypeError: cannot unpack non-iterable NoneType object` |
| `last.age_s` 一律写 `0` | `test_age_is_null_when_the_timestamp_is_unknown` 红：`AssertionError: 0 is not None` |
| 回执照说成功（`saved: True, write: None`） | 同上停用用例红：`AssertionError: True is not false` |
| 面板把成功与「只在内存」合并（`writeReceiptText` 直接返回空） | `test_receipts_and_banner_speak_truthfully` 红：6 条 `FAIL`（没写进盘 / 原因 / 后果 / 失败三种话） |
| `status` 不出现 `state_write` | `test_status_carries_the_write_side_record` 红：`KeyError: 'state_write'` |

## 真机证据

真 `Pool` 在 `/tmp` 临时目录，构造完成后把 `runtime/` 临时 `chmod 0o555`（`finally`
里恢复），走真 `server.Handler`（真的 HTTP、真的 token），做一次节点停用与一次条目保存。
当前 uid=1000（非 root），chmod 拦得住。唯一桩是 `pool.reload`（临时目录里没有内核，
重载只回一份固定回执）；状态写盘仍是真 Pool。

```
runtime_mode_during_test=0o555 uid=1000
disable_http=200 saved=False file=disabled_nodes.json
  reason=PermissionError: [Errno 13] Permission denied: '.../runtime/disabled_nodes.json.tmp'
  consequence=重启后会退回上一份：停用/启用只在内存里生效
disable_memory_has_n1=True disk_has_disabled_file=False
entries_http=200 saved=False file=port_entries.json
  reason=PermissionError: [Errno 13] Permission denied: '.../runtime/port_entries.json.tmp'
  applied={'applied': False, 'reason': '运行时未就绪'}
entries_memory_ports=[20083] disk_has_entries_file=False
status.state_write.failures=2
status.state_write.last={"age_s": 0, "consequence": "只在内存里生效：重启后会退回上一份",
  "file": "port_entries.json", "reason": "PermissionError: ...", "ts": ...}
service_log_lines=["state write failed: disabled_nodes.json (...)；重启后会退回上一份：...",
  "state write failed: port_entries.json (...)；只在内存里生效：重启后会退回上一份"]
status.read_side.state_errors=[]
```

两个动作都在内存里生效（`disabled_nodes` 有 n1、`port_entries` 有 20083），盘上都没
留下文件；回执、`status.state_write`、`service.log` 三处说的是同一份原因与后果；
读侧 `state_errors` 保持空——写侧和读侧没有混成一句。
