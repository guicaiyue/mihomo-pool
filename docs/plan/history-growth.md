# configs/history 只增不减（看板 item 98）

## 为什么

`mihomo_mgr.py` 的 `add_source()` 每次导入 / 刷新 / 恢复都往 `configs/history/` 写一份
**完整副本**（文件名 `YYYYmmdd-HHMMSS-<name>`）。这个目录在持久卷上（生产是 NAS 上的
bind），而全仓库没有条数、字节或天数上限，也没有任何一行代码删过它。

盘写满之后第一件坏掉的东西不是留档，是所有状态写盘：条目存不进、设置存不进。item 97
给 `runtime/mihomo.log` 加了上限之后，这个目录就是下一个能把卷写满的。

面板也一个字不说它占了多少：`/api/v1/config` 只回最近 50 个文件名 + 各自字节数，
配置页那张表只有「文件 / 大小 / 恢复」三列；`/status` 完全不提这个目录。`index.html`
原来那句「最多展示 50 条」说的是列表，磁盘上一条都不少，读起来却像有上限。

还有一件没人说的事：`/api/v1/history/restore` 会把留档读出来再走 `add_source()`，
`add_source()` 又写一份新留档——**「恢复」这个动作本身在给这个目录加东西**。

## 证据（本轮读码 / 本地实测，基线 `b5ee80d`）

- 写：master 上 `mihomo_mgr.py:2777-2782`（`stamp` + `open(..., "wb")`），没有
  `unlink` / 上限判断；另一条老写入路径 `import_source()` 也写同一个目录。
- 读：`server.py:576-581` 的 `sorted(os.listdir(hist_dir), reverse=True)[:50]`
  （先列全部再切）；恢复在 `server.py:737-747`。
- 本机这份：6 个文件 / 708 KB，最大一条 527 KB（`20261211-184841-sub.txt`）；一次
  订阅刷新就是一次整份复制。
- 生产（NAS）这份多大**本轮没读到**：本会话 `ssh xrznas` 报
  `/etc/ssh/ssh_config.d/20-systemd-ssh-proxy.conf` 权限错（本机 ssh 配置问题，不属于
  本仓库、也不去动它），所以不编线上数字，以代码与本地数据为据。

## 改法

### 一、上限与清理（写入路径触发）

```python
HISTORY_MAX_FILES = 50      # 条数上限，MPOOL_HISTORY_MAX_FILES 覆盖
HISTORY_MAX_BYTES = 0       # 总字节上限，0 = 不限；MPOOL_HISTORY_MAX_BYTES 覆盖
HISTORY_LIST_LIMIT = 50     # 面板表格最多列最近这么多份
HISTORY_STATE_NAME = ".prune-state.json"   # 最近一次清理的记录（点文件，不算留档）
```

`add_source()` 写完新留档之后调 `_prune_history(keep_path=刚写的那份)`：

- 按文件 mtime 从老到新扫一遍，**先删最老的**，直到 `条数 ≤ 上限` 且
  `总字节 ≤ 上限`（字节上限为 0 时不看字节）；
- 循环里显式跳过 `keep_path`（按 basename 比），**绝不删刚写的那一份**；
- 删不动（`OSError`）不抛、不吞：继续试下一份，`failed` 记住次数、`reason` 带系统原文
  （哪个文件、什么错误）；
- 上限没达到也算失败并说清：新留档自己就超过字节上限（保留它，不能删）、条数上限被设成
  0（只剩刚写的一份）都 `failed ≥ 1`；
- 只有真的删了东西或出了问题才更新 `.prune-state.json`（`ts` / `pruned` /
  `pruned_bytes` / `failed` / `reason`）；什么都没发生不刷时刻。

`import_source()` 这条老的单来源写入路径也走同一个 `_write_history()`，否则目录还能从
另一条路长起来。

**「写 + 清理」在同一把锁里串行**（评审补充）。服务是 `ThreadingHTTPServer`，两条导入
可以同时进 `_write_history()`；不串行时 A 的清理会删掉 B 刚写的那份、B 的清理再删 A 的，
两边回执都写 `kept=1`、盘上却可能一份不剩。现在 `with self._lock:`（`Pool._lock` 是
`RLock`，reload 等已在锁里的同线程调用重入不会死锁）包住「选文件名 + 写盘 + 清理」。

**同一秒内同名两次导入不会互相覆盖**（评审补充）。时间戳只到秒，撞名时第一个仍是
`YYYYmmdd-HHMMSS-<name>`，第二个起加 `-2` / `-3` 后缀；前面那段时间戳形状不变
（`docs/plan` 与用例都按它读）。选名字和 `open(..., "wb")` 都在锁内，不会两边同时
看到「不存在」后写同一个文件名。

### 二、回执与日志

`add_source()` 的返回多一段 `history`：

| 字段 | 含义 |
|---|---|
| `written` / `file` / `write_error` | 新留档写没写成；写失败时的系统原文 |
| `kept` | 清理后目录里剩几份；**目录读不出来是 `null`**，不是 0 |
| `pruned` / `pruned_bytes` / `pruned_files` | 这次删了几份 / 多少字节 / 哪几个文件 |
| `failed` | 这次没做成的件数：留档写失败 + 删不掉 + 上限没达到 |
| `reason` | 人话原因（多项用「；」连接）；没问题是空串 |
| `max_files` / `max_bytes` | 生效的上限（`max_bytes=0` = 不限） |

日志一行，五个字段一条不落：

```
history: kept=3 pruned=1 pruned_bytes=10 failed=0 reason=
```

留档写失败**不把导入判成失败**：来源本体照常写盘，`action` 照常 `added/updated`，
回执里 `written:false` + `write_error` + `reason`，`failed ≥ 1`。

### 三、目录用量：一份实现，从盘上重算

`Pool.history_usage()`（`status` 与 `GET /api/v1/config` 共用）：

| 字段 | 含义 |
|---|---|
| `path` | `configs/history` |
| `count` / `bytes` | 条数 / 总字节；**目录读不出来是 `null`，不是 0** |
| `bytes_text` | 人话（`691.4 KB`）；读不出来时是空串 |
| `oldest_ts` / `oldest_age_s` / `oldest_age_text` | 最老一份的时刻 / 多久以前 / 文案；给不出是 `null` / `null` / `""` |
| `oldest_file` | 最老一份的文件名；空目录是 `null` |
| `max_files` / `max_bytes` / `max_bytes_text` | 上限（`max_bytes=0` 时文案是空串 = 不限） |
| `list_limit` | 面板表格最多列多少份 |
| `last_prune` | `{ts, age_s, age_text, pruned, pruned_bytes, pruned_bytes_text, failed, reason}`；没有记录是 `null` |
| `last_prune_error` | 记录文件读不出来 / 格式不对时的原因，否则空串 |
| `error` | 目录读不出来 / 个别文件 stat 失败的原因，否则空串 |

约定：

- **每次请求都从盘上重算**（`os.listdir` + `os.stat`），不维护内存计数；重启后数字一样。
- **年龄文案只有 `Pool._age_text()` 一处**；面板只照抄 `oldest_age_text` /
  `last_prune.age_text`，不自己格式化。
- **数字与它的时刻出自同一次扫描**：`oldest_ts` 和 `oldest_age_s` 同一次调用给出。
- **「查过、确实是空」= `count:0` + `error:""`；「读不出来」= `count:null` + `error`**，
  面板两句不同的话。
- `status` 是 GET：只读，**绝不清理**（上限只在写入路径触发）。

`GET /api/v1/config` 的 `history` 列表仍给最近 `list_limit` 份（`{file, size}`，新的在前，
原接口形状不变），另加 `history_usage`。

### 四、面板

「导入」页「历史版本」表**上方**一句（`histHintText()` 纯函数，服务端字段直出）：

- 有数据：`现在 6 份 / 691.4 KB（最老一份 2 天前）；上限 50 份，超过会先删最老的；
  最近一次清理 3 小时前删了 2 份 / 1.0 MB。「恢复」一次也会新增一份留档。`
- 空目录：`还没有留档。上限 50 份…`（**读不出来时是另一句**：`读不出来：<原因>…`）
- 旧服务端没有 `history_usage`：`不知道…现在占多少`（**绝不显示 0 份**）
- 字节上限开了才显示 `上限 50 份 / 256.0 MB`；总数多于列表条数时补一句
  `表里只列最近 50 份`。

表体由 `histRowsHtml()` 渲染：目录读不出来时写「读不出来：…」，**不写「还没有历史」**；
整条请求失败写「这次没取到（不是「没有历史」）」。

## 边界

- 只做 `configs/history/`。`runtime/mihomo.log` 是 item 97，不碰；`configs/sources/*.yaml`
  是来源本体，不删。
- 清理由写入触发（写完新留档之后），不做定时清理、不在 `status()` / `config`（GET）里删文件。
- 「恢复 → 新增一份留档」语义不改：那是一份真实发生过的导入记录，但面板与 README 说清。
- 删不动（权限 / 只读盘）如实报：`failed` 计数、`reason` 带系统原文，原文件不动。
- 新留档自己就超过总字节上限时保留它（绝不删刚写的那一份），`failed` 记 1、`reason`
  说明「上限没达到」，不假装清理成功。
- `.prune-state.json` 是记录不是留档：点文件不计条数、不进列表、不算字节；删掉它只会让
  「最近一次清理」变成不知道。

## todo

- [x] 写失败的用例（后端 + 面板 driver），先看红
- [x] 实现上限、清理、回执与日志
- [x] 实现 `history_usage`（status + config，重算不缓存）
- [x] 面板「历史版本」表上方提示 + 读不出来/空态分开
- [x] README + 本文档
- [x] 评审补充：写 + 清理串行化、同秒同名去重
- [x] 门禁全绿 + 变异验证
- [x] 开 PR、盯 CI（PR #79，gate / build 绿，deploy 对 PR 跳过）

## 门禁（实测）

```
.venv/bin/python tests/run_all.py     → 632/632 passed, 0 skipped
node tools/ui-audit.mjs               → 52 pass / 0 warn / 0 fail · 14 项检查域
node tools/contrast-check.mjs         → 42/42 过 4.5:1
```

面板相关改动（表上方提示 + 空态/读不出来两句）连跑门禁三次全绿。连跑中撞到过一次
固定测试端口被并发门禁占着（`20023` / `20024` 等 `Address already in use`，同一台机器
上另一个 worktree 的门禁在跑），不是本改动引入；那之后连续三次 620/620，评审补充的
3 条并发/同秒用例加入后是 623/623；再 rebase 到 `6f8fa10`（#80/#81 合入）后是 632/632。

开 PR 前 `git fetch` 到 origin/master 已前进（item 97 的 #78 合入，`a144a62`），已 rebase：
`size_text()` 复用 item 97 那份，本分支没有再留第二份实现；632 个用例含 item 97 / item 100
的用例，全部通过。

## 变异验证

33 处就地改错，全部变红；判据是 `subprocess.run(...).returncode`，每次跑前清
`__pycache__` 并用 `python -B`（同秒同大小的 `.pyc` 会悄悄跑变异体）。

（下表由 `.mut/mutate.py` 实跑生成；「红了哪条」取前几条。）

| # | 改错 | 变红的用例 |
|---|---|---|
| B1 | 条数上限判断 `kept <= max` 改成 `<` | `test_count_cap_deletes_oldest_and_keeps_the_new_archive`、`test_default_count_limit_is_fifty` |
| B2 | 清理顺序改成从新到老 | `test_count_cap_…`、`test_delete_failure_…` |
| B3 | 不保护刚写的那一份 | `test_new_archive_over_byte_cap_is_kept_and_reported` |
| B4 | 删不掉的 `OSError` 吞掉（不记 problems） | `test_delete_failure_is_counted_and_reported_not_swallowed` |
| B5 | 留档写失败直接抛出（不再 `written:false`） | `test_archive_write_failure_does_not_fail_the_import` |
| B6 | 目录读不出来报成 0 条 | `test_unreadable_dir_is_not_reported_as_zero` |
| B7 | 给不出的年龄写成 0 | `test_oldest_age_text_comes_from_the_same_scan`、`test_unreadable_dir_…` |
| B8 | `status` 不带 `history_usage` | `test_status_carries_history_usage_and_never_prunes` |
| B9 | 最近一次清理不落盘（只留内存） | `test_last_prune_survives_restart_and_unknown_is_null` |
| B10 | 字节上限判断被短路（永不看字节） | `test_byte_cap_prunes_until_under_the_limit` |
| B11 | 「最老一份」取成最新一份 | `test_oldest_age_text_comes_from_the_same_scan` |
| B12 | 环境变量覆盖失效 | `test_env_overrides_limits` |
| B13 | `failed` 恒 0 | `test_delete_failure_…`、`test_new_archive_over_byte_cap_…` |
| B14 | `reason` 恒空串 | `test_delete_failure_…`、`test_new_archive_over_byte_cap_…` |
| B15 | 写失败却报 `written:true` | `test_archive_write_failure_does_not_fail_the_import` |
| B16 | `kept` 数错（+1） | `test_count_cap_…`、`test_default_count_limit_is_fifty` |
| B17 | `pruned_bytes` 不计 | `test_count_cap_…`、`test_last_prune_survives_restart_…` |
| B18 | 表格列表倒成旧的在前 | `test_config_payload_lists_newest_first_and_carries_usage` |
| B19 | 写 + 清理不在 `Pool._lock` 里 | `test_write_and_prune_run_under_the_pool_lock`、`test_concurrent_writes_with_cap_one_leave_exactly_one_archive` |
| B20 | 同秒同名不去重（后一份覆盖前一份） | `test_same_second_writes_get_distinct_names_and_both_files` |
| S1 | `/api/v1/config` 不带 `history_usage` | `test_config_endpoint_reports_history_usage` |
| P1 | 面板不再说「恢复也会新增」 | `test_hint_and_rows_render_from_server_fields` |
| P2 | 空目录说成「读不出来」 | 同上 |
| P3 | 读不出来说成「还没有留档」 | 同上 |
| P4 | 表体忽略读不出来的错误 | 同上 |
| P5 | 不显示字节上限 | 同上 |
| P6 | 不显示最老一份的年龄 | 同上 |
| P7 | 旧服务端（没用量）报 0 份 | 同上 |
| P8 | 不说明表里只列最近 N 份 | 同上 |
| P9 | 没查成说成「还没有留档」 | 同上 |
| P10 | 清理记录坏了当没有 | 同上 |
| P11 | 不显示最近一次清理 | 同上 |
| P12 | 空表什么也不写 | 同上 |
