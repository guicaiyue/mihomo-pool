# 内核日志只增不减（看板 item 97）

## 现状：一份没人删的文件

`runtime/mihomo.log` 是内核的 stdout/stderr。`ensure_running()` 把它打开成
`open(..., "ab")` 交给子进程，然后就没有下文了：

| | |
|---|---|
| 谁在写 | 内核自己（面板只负责把 fd 递过去） |
| 谁在删 | **没人**。全仓库没有轮转 / 截断 / 上限（`grep -rn mihomo.log` 只有读、没有删） |
| 放在哪 | `runtime/`——持久卷（compose 里是命名卷，NAS 上是 bind） |
| 出事的顺序 | 盘写满 → **第一件坏的事是所有状态写盘**：`_write_state_text` 的 `.tmp` 写不进去，端口条目、设置、订阅索引、禁用节点……在全都没了；日志本身反而还在 |

所以「日志涨」不是一个关于日志的问题，是一个关于**其它所有东西**的问题。而面板上
一个字都不说它有多大、上限是多少、轮转过没有——用户唯一能做的就是 `docker compose
down` 然后手工删文件。

第二处毛病在同一份文件上：`_mihomo_log_tail()` 为了最后 800 字节把**整份文件**读进内存
（`fh.read()[-800:]`），读不出来时返回 `""`——那个 `""` 拼进异常信息里，读起来就是
「内核日志是空的」。而这条路径恰恰是出事的时候（内核启动即退出），文件正好最大。

## 改法

### 一、有上限

```python
CORE_LOG_MAX_BYTES = 8 * 1024 * 1024    # 超过就轮转
CORE_LOG_KEEP_BYTES = 1 * 1024 * 1024   # 轮转只把最后这么多字节另存为 .1
CORE_LOG_TAIL_BYTES = 16 * 1024         # 尾读上限
CORE_LOG_TAIL_SHOW_BYTES = 800          # 回到异常信息里的字节数（保持既有语义）
CORE_LOG_CHECK_S = 60.0                 # _supervise() 里这条检查的限频
```

文件不超过上限时**一个字节都不动**（连 `.1` 都不碰）。

### 二、轮转 = copytruncate

1. 从文件尾 seek，只读最后 `CORE_LOG_KEEP_BYTES` 字节（不整份读）；
2. 截断点通常落在一行中间：那半行前面没有行首，复制进 `.1` 就是开头一行乱码——所以
   从截断点往后找第一个换行，从那里开始留（截断点正好在行首时整段保留，先读前一个
   字节判断，不白丢一行）；
3. 写到 `mihomo.log.1`：`<path>.tmp` + `fsync` + `os.replace`，与状态文件同一套规矩
   （`_write_state_bytes`，二进制版）；
4. **`os.replace` 成功之后**才把 `mihomo.log` 截成 0（`r+b` + `truncate(0)` + `fsync`）。

内核不需要重开 fd：`O_APPEND` 的写者在文件被截断后从 0 继续写。实测见文末。

记下来的量是**「从 `mihomo.log` 上截掉多少」**（截断那一刻的真实大小），不是「从盘上
消失了多少」：其中最多 1 MiB 就在 `.1` 里。也不是「还能查到多少」——`.1` 每次轮转都会
被 `os.replace` 覆盖，更早那一轮的尾部已经不在了。这个语义写死在 `logs_view()` 的
docstring 与 `truncated_bytes` 字段名里，面板措辞里不出现「丢」。

### 三、失败不许静默，也不许动原文件

`.1` 写不进去（权限 / 盘满 / 目录只读）时**原文件保持完整**：宁可还超着，也不丢证据。
原因记进进程内的 `log_health`，`status.logs.mihomo.error` 与面板照实说；失败次数
（`rotate_failures`）也留着。截断那一步失败时 `.1` 已经是完整证据，同样记 error、
原文件还在，下一轮 60 秒检查再试。

`rotate_core_log()` 自己永不抛异常，`_supervise()` 里的调用还包了一层 try/except：
**看护线程死掉比日志涨更难发现**。

### 四、什么时候检查

- `ensure_running()` 真正 `open(..., "ab")` **之前**一次：那一刻旧内核已退出、新内核
  还没起来，没有写者，是 copytruncate 最安全的时点；
- `_supervise()` 里 ≤ 60 秒一次：平时只 `os.stat`，超上限才动。这个检查**放在
  `core_alive()` 那几个 early return 之前**——内核好好跑着、日志一直涨正是最需要
  限流的场景，放到 `if self.core_alive(): return` 后面就等于永远不查。它用自己的
  独立时间戳，5 秒的探活限频吃不掉它；
- `status()` **绝不轮转**：GET 只读，不许把「打开面板」变成一次改盘。

### 五、尾读只读尾部

`_mihomo_log_tail()` 从文件尾 seek 读 ≤ `CORE_LOG_TAIL_BYTES`，返回最后 800 字节
（`\n` → ` | `，语义不变）。「文件不存在」「读不出来」「文件是空的」三句话分开——
现在是同一个空串。本函数不抛异常：它的调用方正在拼异常信息，这里再抛会把真正的原因
盖掉。

### 六、status 给证据

`status.logs`（唯一事实源是 `logs_view()`，面板不重算）：

| 字段 | 含义 |
|---|---|
| `path` | 内核日志路径 |
| `exists` | 文件在不在（`false` = 内核还没启动过，与「0 字节」分得开；`null` = 判不了） |
| `size_bytes` | 字节数；**读不出来是 `null`**，同时 `error` 说原因 |
| `size_text` | 人话（`3.2 MB`）；读不出来时是 `""` |
| `cap_bytes` / `cap_text` | 上限（8 MiB） |
| `keep_bytes` / `keep_text` | 轮转保留量（1 MiB） |
| `rotations` | **本进程**成功轮转次数 |
| `truncated_bytes` / `truncated_text` | **本进程**累计从 `mihomo.log` 上截掉的字节（含随后写进 `.1` 的那段，最多 1 MiB）；**不是**「丢了多少」，也**不是**「还能查到多少」——`.1` 每轮被覆盖，更早的尾部同样不在了 |
| `rotate_failures` | 本进程轮转失败次数 |
| `last_rotate_ts` / `last_rotate_age_s` | 最近一次轮转的时刻 / 多久以前；给不出是 `null` |
| `last_rotate_source` | `process`（本进程转过）/ `file`（本进程没转过，但盘上有 `.1`，时点取它的 mtime）/ `""`（不知道） |
| `rotated_file` | `{name, bytes, bytes_text, age_s}` 或 `null` |
| `error` | 此刻的问题：大小读不出来 / 最近一次轮转失败（后来成功轮转过就算历史，不再报） |

两条约定：

- **`rotations` / `truncated_bytes` 只是本进程的**，重启归零是事实；证据不因重启消失靠
  的是 `.1` 与它的 mtime（`last_rotate_source: file`）。
- **给不出的时点一律 `null`，绝不写 0**——0 读起来是「刚刚」。

### 七、面板

「运行状态」卡下面一行小字（`logCardText(logs)` 纯函数，真跑）：

| 服务端给的东西 | 面板说 |
|---|---|
| 没有 `logs` 字段（旧服务端） | 不知道内核日志多大（**绝不显示 0 MB**） |
| `exists: false` | 内核日志还没有（内核还没启动过） |
| `size_bytes: null` + `error` | 内核日志多大读不出来：<原因>（标红） |
| `last_rotate_source: process` | `3.2 MB / 上限 8.0 MB（本进程轮转过 1 次，最近 2 小时前，从日志文件上截掉 8.0 MB）；mihomo.log.1 留着最近一次轮转的尾部 1.0 MB（2 小时前）` |
| `last_rotate_source: file` | `…（进程重启前轮转过）；mihomo.log.1 留着最近一次轮转的尾部 1.0 MB（30 分钟前）` |
| `rotated_file` 有值（两个分支都算） | 追加 `；mihomo.log.1 留着最近一次轮转的尾部 Z（W 前）`——它才回答「还能查到多少」 |
| 都没有 | `…（还没轮转过）` |
| `error`（轮转失败） | 标红 + 原话（含「原文件没动」） |
| 刚过上限、还没轮到检查 | `…；已超过上限，后台检查时会轮转`（不标红，不冒充已处理） |

措辞约定：面板这一行**不出现「丢」字**。「截掉」既不是「从盘上消失了多少」（`.1` 里
就有最多 1 MiB），也不是「还能查到多少」（`.1` 每轮被覆盖）。

红色要自己一条 CSS：`.card .v .sub`(0,3,0) 压得过 `.err`(0,1,0)，所以
`static/app.css` 里必须有 `.card .v .sub.err{color:var(--danger-text)}`（上一轮已加，
这一条断言再钉一次）。

### 八、示例 compose 也封住 stdout

仓库根 `docker-compose.yml` 加上与 `deploy/nas/docker-compose.yml` 一致的
`logging: {driver: json-file, options: {max-size: "20m", max-file: "3"}}`：面板日志按天
写满磁盘是部署机经典事故。`tests/test_docker.py` 钉住**两份**都不能缺这三个值。

## 边界（写下来，不只写在代码里）

- **copytruncate 的诚实**：从「读尾部」到「截断」之间内核新写进来的字节会被一起截掉；
  而截掉的字节里最多 1 MiB 就在 `.1` 里。所以 `truncated_bytes` 记的是**截断那一刻的
  文件大小**（这一次从 `mihomo.log` 上截掉的量），既不是「超过上限多少」，也不是「从盘上
  消失了多少」；`.1` 每轮被覆盖，更早的尾部同样不在了——「截掉」不等于「还能查到」。
  实测下面有具体数字。
- **只在本进程做**：面板是唯一知道 fd 语义的人；外部脚本（logrotate）轮转这个名字等于
  跟内核手里的 fd 抢字节，不在本仓库的责任范围里。
- **不碰 `start.sh` / `deploy/mihomo-pool.service`**：`runtime/service.log` 是 shell
  `nohup ... >>` 的重定向 fd，面板改名/截断它只会让 shell 继续写旧 inode；而生产
  （docker / systemd）根本不写它——容器日志走 compose 的 `logging`，systemd 走 journald。
- **不删 `.broken-*`，不清理 `configs/history/`**：那是另一件事（各开 item），这一轮只
  给内核日志加上限。
- **`/health` 不接**：健康检查回答「进程在不在」，日志大小不该把容器翻成 unhealthy。
- **面板只读**：`GET /api/v1/status` 只 stat，不动文件。

## 门禁

- `tests/test_mgr.py::TestCoreLogRotation`（21 条）：上限常量、没超上限一字节不动、
  超上限 copytruncate 且 `.1` 只留完整行（含「截断点正好在行首不白丢一行」）、
  `truncated_bytes` = 截断那一刻大小且**严格大于**留在 `.1` 里的字节数（把「留下的那段
  也算在截掉里」钉成明写语义；改成 `size - len(tail)` 这条就红）、连续两轮后 `.1` 是
  第二次的尾部（不拼接、不是第一次的；`rotated_file` 的大小与年龄跟着第二次）、
  写者边写边轮转时保留量也不超过 KEEP、.1 写失败时原文件原样 + error 说清 + 不计成功、
  失败之后又成功不继续标红（失败次数留着）、尾读只读尾部（记录 `read()` 真实字节数）、
  missing/empty/unreadable 三句话分开且不抛、上一次进程的 `.1` 仍在（`source: file` +
  age）、新池给 `null` 不写 0、`status` 给 `logs` 且连取三次也不轮转、`status` 契约里
  只有 `truncated_*`、没有 `dropped_*`、`_supervise()` 在内核活着时也查（且 60 秒内不再动）、
  轮转抛异常时看护不退出、`ensure_running()` 先轮转再 `open`。
- `tests/test_panel_js.py::TestLogCardText` 真跑 `index.html` 的 `logCardText`：
  旧服务端 / 读不出来 / 没轮转过 / 本进程轮转 / 只有 `.1` / 轮转失败 / 刚超上限 /
  还没有文件，八种话各断言；不许出现 `0 MB`、`undefined`、半角括号；**process 与 file
  两个分支都不许出现「丢」字**，且 `rotated_file` 有值时必须写出 `mihomo.log.1` 与它的
  `bytes_text`。
  （这条驱动自己的方法名必须是 `test_` 开头：第一版写成 `_run`，unittest 一条都不跑，
  变异 7/9 全绿——正是本仓库「驱动漏尾巴、变异全绿」那一族，靠变异验证抓了出来。）
- `tests/test_panel_js.py::TestLogCardWiring`：`refresh()` 递的是 `status.logs`、
  标红走 `logs.bad`、面板不许自己算 `size_bytes`、CSS 里有 `.card .v .sub.err`。
- `tests/test_docker.py::TestCompose.test_container_logs_are_capped_in_both_sample_compose_files`：
  两份 compose 的 `logging` 三个值都在。
- 全量 `tests/run_all.py` **604/604**（本轮基线是 master a144a62 的 602/602，+2，无 SKIP，exit 0）；
  `node tools/ui-audit.mjs` 52 pass / 0 fail；`node tools/contrast-check.mjs` 42/42。

## 变异（各自红，逐一跑过门禁）

| # | 变异 | 变红的门禁 |
|---|---|---|
| 1 | 删掉超上限判断（永远不轮转） | `test_over_the_cap_rotates_by_copytruncate_keeping_whole_lines` |
| 2 | 转完不截断（`.1` 写好就返回） | 同上：`mihomo.log` 应为 0 字节 |
| 3 | 保留半行（`return data` 不找换行） | 同上：`.1` 第一行不是行首 |
| 4 | 尾读退回 `fh.read()[-800:]` | `test_log_tail_reads_only_the_tail`（read 字节数 > 16 KiB） |
| 5 | 读不出来返回 `""` | `test_log_tail_says_missing_empty_and_unreadable_differently` |
| 6 | 轮转失败静默（不记 error） | `test_a_failed_rotation_leaves_the_original_alone_and_is_reported` |
| 7 | `.1` 存在但面板说「还没轮转过」 | `TestLogCardText` |
| 8 | `status()` 里顺手轮转 | `test_status_reports_logs_and_never_rotates` |
| 9 | 面板把没有 `logs` 当 0 MB | `TestLogCardText` |
| 10 | 面板改回「共丢」 | `TestLogCardText`（「共丢」与「不许出现丢」两条断言） |
| 11 | `truncated` 改成 `size - len(tail)` | `test_over_the_cap_rotates_by_copytruncate_keeping_whole_lines`（`truncated_bytes` 必须等于截断那一刻的大小） |
| 12 | process 分支去掉 `.1` 那句 | `TestLogCardText`（process 必须含 `mihomo.log.1` 与它的 `bytes_text`） |
| 13 | 只改服务端字段名、`status` 里仍发旧字段名 | `test_status_exposes_truncated_bytes_and_no_dropped_alias` |

## 实际验过的（真实文件，不是 mock）

用一条真实的 shell 写者模拟内核手里的 append fd（`while :; do printf ...; done >> log`），
日志涨过 8 MiB 时调用 `rotate_core_log()`：

```
size at check:                        8,535,156 B
rotate result:                        rotated=True, truncated=8,544,744, kept=1,048,560
「读尾部」到「截断」之间写进来的字节:    9,588 B（一起被截掉，记进 truncated_bytes）
轮转后 mihomo.log:                     0 B（写者立刻从 0 继续追加）
300ms 之后 mihomo.log:                7,145,712 B（fd 不用重开，copytruncate 成立）
mihomo.log.1:                         1,048,560 B（≤ 1 MiB），开头是完整一行（无半行乱码）
last_rotate_source:                   process；rotations=1；error=""
```

把 `mihomo.log.1.tmp` 做成目录模拟「写不进去」：`rotated=False`，原文件 8,397,298 B
一个字节没动，`.1` 不存在，`status.logs.mihomo.error` 是
`内核日志轮转失败（mihomo.log.1 写不进去：[Errno 21] Is a directory: '<tmp>/runtime/mihomo.log.1.tmp'）：原文件没动，mihomo.log 仍是 8.0 MB`
（`<tmp>` 是用例的临时目录），`rotate_failures=1`、`rotations=0`。

再把这台假池子的真 `logs_view()` 回执喂给面板真在跑的 `logCardText()`：

```
本进程轮转过: 内核日志 0 B / 上限 8.0 MB（本进程轮转过 1 次，最近 0 秒前，从日志文件上截掉 8.0 MB）；mihomo.log.1 留着最近一次轮转的尾部 1.0 MB（0 秒前）
只有 .1:     内核日志 32 B / 上限 8.0 MB（进程重启前轮转过）；mihomo.log.1 留着最近一次轮转的尾部 1.0 MB（30 分钟前）
```

## 记法

- 「有上限」这件事必须落在**写者旁边**：外部的 logrotate 不知道谁握着 fd，而面板知道
  自己给内核递的是哪个文件。上限值放模块级常量，下一个人一眼能看到。
- 「轮转失败」与「轮转过」是两件事：前者要红、要给原因、要保证原文件不动；后者只说明
  文件被处理过。**失败之后成功一次不等于从没失败过**（计数留着），也不该继续标红
  （那会变成一个永远消不掉的假警报）。
- 证据不因重启消失这条规矩，这轮又用了一次：`rotations` 是本进程的，`.1` 的 mtime 是
  上一轮的；面板把两者分开说，而不是把「本进程 0 次」读成「从来没轮转过」。
- 「截掉」和「丢掉」是两件事：copytruncate 先复制尾部再截断，被截掉的字节里有一段
  （≤ 1 MiB）还留在 `.1`；而 `.1` 每轮被覆盖。一个数同时被当成「丢了多少」和「还能
  查到多少」时，用户会以为日志已经查不到了——所以字段叫 `truncated_bytes`，面板措辞
  里不出现「丢」。
