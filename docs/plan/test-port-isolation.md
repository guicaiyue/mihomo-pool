# item 99：门禁用例绑固定端口 → 并行跑两套门禁互撞

> 分支 `fix/test-port-isolation`（从 `origin/master` 6f8fa10 切出）。只改 `tests/` 与本文；
> 生产代码、`deploy/`、compose、版本号一律没动。只推 origin，不碰 upstream。

## 现象（本机实测，2026-12-13）

这台机器上同时跑着几套门禁（不同 agent / worktree）。它们在各自 checkout 里都会 bind
写死的 `20021` / `20023` / `20094-20099` / `20095` 这些口，后起的进程拿到：

```
OSError: [Errno 98] Address already in use
```

动手前 `ss -ltn` 能直接看到别的门禁进程占着 `20094`、`20096`、`20023-20025` 等口。

**为什么会被读成「改动坏了」**：traceback 落在 `_FakePeer.__init__` 的
`self.sock.bind(...)` 或用例里的 `holder.bind(...)`，跟这次 diff 一点关系没有；两台机器
/ 两个 worktree 同时复跑时红法还不一样。于是「本地复跑门禁」不再可信，核 PR 只能拿 CI
当唯一证据——而 CI 的隔离 runner 上根本复现不了这个问题。

基线（改动前，本工作树 `origin/master`）：

```
$ .venv/bin/python tests/run_all.py
Ran 611 tests in 38.450s

FAILED (failures=2, errors=2)
mihomo-pool tests: 607/611 passed
exit=1
```

4 条红全是端口被别的进程占着：

- `test_mgr.TestPickAsksWhoAnswers.test_goes_through_when_our_own_listener_answers`
- `test_mgr.TestPickAsksWhoAnswers.test_hands_the_url_out_when_the_answer_is_unreadable`
- `test_api.TestApi.test_pick_on_a_port_someone_else_answers_is_409`
- `test_api.TestApi.test_pick_on_our_own_listener_still_hands_out_the_url`

任务书写「当前 master 602 条」；本工作树 `origin/master` 实测是 611 条（master 已前进）。
改动前后都按真实输出记 611，**条数不变**。

## 写死端口的清单（迁移前）

共 **8 处 bind 代码、25 个写死端口的调用点、18 个不同的端口号**：

| 文件 | 造 socket 的地方 | 写死的口 |
|---|---|---|
| `tests/test_mgr.py` | `_FakePeer.__init__` | 20021 / 20023 / 20024 / 20025 |
| | `TestCoreSupervision._foreign_peer` | 22102（配套 22101/22103 也是写死数据） |
| | `TestPortOccupancy._occupied` | 20000 / 20050 / 20097 / 20098 |
| | `TestPortOccupancy._socks_listener` | 20001 / 20003 / 20095 |
| | `TestPortOccupancy._our_listener` | 20001 / 20005 / 22101 |
| | `TestListenersSweep._answering` | 20811 / 20812 |
| `tests/test_api.py` | `_AnsweringPort.__init__` | 20094 / 20096 |
| | 4 条用例里的内联 `holder.bind` | 20095 / 20097 / 20098 / 20098 |

另有一类**只把端口号当条目数据、自己不 bind** 的用例，也依赖「这个口此刻没人占」：

- `test_mgr.TestPortModel` 里一批 `save_port_entry({"port": 20001..20010, ...})`：生产代码
  `save_port_entry` 会查宿主占用，所以这些用例要求 20001-20010 是空的；
- `test_mgr.TestCountryZones` 把 20000-20050 当分配结果/绑定值；
- 断言「这个口上没人听」的 `20002` / `20004` / `20813` / `20022` 等。

这些不 bind，但同机真有进程占住时会红。本轮没有把几百处数据口全改（会动大量断言），
而是让助手的候选段避开 `20000-20099`（见下），并对确实要 bind / 要验占用的用例逐个迁移。

## 共用助手：`tests/portpool.py`

只有这一个模块负责挑口，不再散着写：

- 候选口只在面板合法段 **20000-20999** 内；实际扫 **20200-20998**，给
  `20000-20099` 的数据口和 `20999`（越界用例）留出来；
- 起点按 pid 派生：`20200 + pid * 37 % 799`，向上扫、到尾回卷；
- 每个候选口都**真 `bind + listen` 一次**，`EADDRINUSE` 就换下一个，最多 64 个；
  失败信息里列出试过的口（例如 `端口池 20000-20999 里找不到能 bind 的口（... 试了 1 个）：20098`）；
- 要占口的用例（`_FakePeer` / `_occupied` / `_socks_listener` / `_our_listener` /
  `_answering` / 内联 holder）拿到的是**已经 bind+listen 的 socket 和它的口**，
  不是「先探空、关掉、再用」，占和用之间没有窗口；
- `hold_pair()` 给「第一个口被占、下一个口该被分配」的用例（分区同步）用；
- `free_port()` / `free_ports(n)` 只给「这个口上应该没人听」的用例；
- 不加 sleep、不靠超时；正常跑不打印噪音；断言/失败信息里都带实际端口号（原来的
  `"端口 20098 已被..."` 已改成按实际口拼的 f-string / `%d`）。

`tests/run_all.py` 另加了一小段 `flock`，只把「import 测试模块」这一小步串行化：
`test_api` 在 import 期会构造 `server.POOL`，生产代码写 `runtime/local.json` 时用的是
固定 `.tmp` 名，两套门禁同时 import 会互相 `os.replace` 掉对方的 tmp（详见下面 c 项）。
用例本身仍然并行跑，端口隔离不靠这把锁。

## 助手保证什么，不保证什么

保证：

- 同一台机器上并行跑两套**新版**门禁时，占口用例不会挑到同一个口；撞了会重试下一个，
  不会把环境冲突报成用例失败；
- 占口用例没有「探空—关掉—再 bind」的窗口；
- 被测算例仍然走「端口在 20000-20999 段内」的校验路径（候选段就在合法段内）。

不保证：

- **只用端口号、不自己 bind 的用例**仍依赖 `free_port()` 返回那一刻口是空的；那几微秒
  被别的进程抢走只能重跑（本轮 `(c)` 两轮并行实测没再出现）；
- 同机若还跑着**旧版**门禁，旧版仍会占 `20000-20099` 里的数据口；本轮的保证只覆盖新版
  之间、以及新版自己挑的口；
- 不改变生产代码的占用检查，也不改变 CI 隔离 runner 的行为；
- 不覆盖 `runtime/local.json` 这类状态文件的并发写（`run_all.py` 的 import 锁只覆盖
  import 期，用例里各自的临时目录本来就是每进程独立的）。

## 验收（本工作树实测）

### a. 门禁

```
$ .venv/bin/python tests/run_all.py
Ran 611 tests in 39.014s

OK
mihomo-pool tests: 611/611 passed
exit=0
```

`0 skipped`（`run_all` 只在有 skipped 时才打印该后缀）。基线 611 条 → 改动后 611 条，
条数不变，失败从 4 降到 0。

三条门禁一起（项目 `pipeline.conf`）：

- `tests/run_all.py`：`611/611 passed`，exit 0；
- `node tools/ui-audit.mjs`：`52 pass / 0 warn / 0 fail · 14 项检查域`，exit 0；
- `node tools/contrast-check.mjs`：`42/42 过 4.5:1`，exit 0。

### b. 确定性撞车反证

另起一个进程先把迁移前写死的口全占住：

```
READY 20021,20023,20094,20095,20096,20097,20098,20099
```

再跑受影响的模块 `test_mgr` + `test_api`：

```
Ran 399 tests in 12.024s

OK
exit=0
```

说明这些用例不再依赖 20021 / 20023 / 20094-20099 这几个具体口。

### c. 并行两套门禁

同一个 checkout 里同时起两个 `tests/run_all.py`。

第一次（修 `local.json` 共享点之前）：

```
A: 611/611 passed, exit=0
B: FileNotFoundError: [Errno 2] No such file or directory:
   '.../runtime/local.json.tmp' -> '.../runtime/local.json'
   exit=1
```

这是 import `server.py` 时两进程抢同一个 `.tmp`，不是端口问题；已在 `tests/run_all.py`
用 import 锁修掉。修后连续三轮：

```
第 2 轮：A 611/611 exit=0，B 611/611 exit=0
第 3 轮：A 611/611 exit=0，B 611/611 exit=0
第 4 轮：A 611/611 exit=0，B 611/611 exit=0
```

### d. 变异反证

把 `portpool._candidates()` 改成永远 `yield 20098`（等于退回固定口），保留 b 项的占口
进程，再跑 `test_mgr` + `test_api`：

```
Ran 399 tests in 6.252s

FAILED (failures=14, errors=37)
exit=1
portpool.PortPoolError: 端口池 20000-20999 里找不到能 bind 的口
（127.0.0.1 上试了 1 个）：20098
```

恢复 `_candidates()`、清 `__pycache__`（全程 `-B`）后重跑 b：`399 tests ... OK`。
说明绿是靠新机制挑口，不是靠旧字面量恰好空着。

## 改了哪些文件

- `tests/portpool.py`（新增）：端口池助手；
- `tests/test_mgr.py`：6 个造 socket 的 helper 与 19 个调用点迁移，断言改成实际端口；
- `tests/test_api.py`：`_AnsweringPort` 与 4 处内联 holder、2 个调用点迁移，断言改成实际端口；
- `tests/run_all.py`：import 期 `flock`，修 `runtime/local.json.tmp` 的并行抢写；
- `docs/plan/test-port-isolation.md`：本文。

## 未做 / 留给后续

- `TestPortModel` / `TestCountryZones` 里大量**纯数据口**（20001-20010、20000-20050）
  没有逐个改成动态口：它们不 bind，只在「同机真有服务占住该口」时才红；助手已避开
  这段，旧版门禁仍占着时属于已知残余（见「不保证」）。
  → **item 103 已处理会真查宿主占用的那一半**（2026-12-13，见下一节）。
- 没有改生产代码、`deploy/`、compose、版本号；没有合并 master。
- CI：`gate` 已过（PR checks）；`docker.yml` 的 PR `paths` 不含 `tests/`、`docs/`，
  build 不会自动触发，本轮手动 `workflow_dispatch` 跑过 build + 冒烟并通过
  （`publish=false`，deploy 跳过）。本机证据如上。

## item 103：数据口不再依赖 20000-20099 此刻空闲

> 分支 `test/gate-data-ports`（从 `origin/master` 611fdf1 切出）。只改
> `tests/test_mgr.py`、`tests/portpool.py` 与本文；生产代码、面板、部署一律没动。

### 为什么上一轮不够

上一轮把「用例自己 bind 的口」搬进了 `portpool`，但同一族还有两半没搬：

1. **数据口写死**：`TestPortModel` 里 `save_port_entry({"port": 20001, ...})` 这类
   用例不自己 bind，可生产代码对**新条目**会调 `host_port_busy(port)`。本机另一个
   mihomo 真实监听 **20000-20031**（`ports.conf` 的注释与 NAS 部署都记着这段要避开），
   那个 mihomo 一起，这些用例就红——红法与 diff 无关。
   `TestCountryZones` 的分配断言同样写死在这段里：分配器按 `port_range` 从低往高找
   空闲口，20001 被占，结果就从 `{JP: 20001}` 变成 `{JP: 20002}`。
   `TestListenersSweep` 的 20814-20820 是同类数据口（不 bind、探测多为 mock，影响小）。
2. **窗口型**：`free_port()` 只保证「探的那一刻」口是空的；返回到用例真去连/真去查
   之间被别的进程抢走，断言 `LISTENER_NONE` 的用例会看到 `foreign`/`ok`。

### 判据：这三类现在依赖什么

- `TestPortModel` 里**会触发 `host_port_busy()` 的调用点**（新建条目 / 启用条目）一律
  先用 `portpool.free_port()` / `free_ports(n)` 拿口，再拿这个口号去断言；
- `TestCountryZones` 给被测池子注入 `p.port_range = portpool.process_range(20)`，
  断言改成「这个进程窗口里的第 1/2/3 个口」，不再出现 20000/20001/20050；
- `TestListenersSweep` 的 20814-20820 → `free_ports(2)` / `free_port()`，断言跟实际口号；
- 字面量没有清零（`_entry(20001)` 这类「纯生成/pick」图层仍用它，它们既不 bind 也不查
  宿主占用）。**判据不是 grep 出没有 2000x，而是「跑的时候会不会去碰宿主端口」**。

`portpool` 只加了一个小助手 `free_block(count)`（复用 `_candidates()` 与
`_bind_one()`，不另写一套扫描）：从 pid 派生起点向上找一段**连续**、此刻整段都能
bind 的口，边扫边 bind 住、扫完一起放掉。`process_range(width)` 改为返回
`free_block(width)`——把「窗口里某个口正好被占、分配结果跳格」这种巧合压掉。

### 反证：修前（本机真实复现）

另起进程真 `bind+listen` 20001 与 20050（20000-20031 是那个 mihomo 的段；20050 用来
验「绑定口被别人占着」这条），测试进程之外：

```
READY 20001,20050
host_port_busy(20001)=True host_port_busy(20050)=True
```

再跑受影响的三个类（`cd tests && ../.venv/bin/python -m unittest
test_mgr.TestPortModel test_mgr.TestCountryZones test_mgr.TestListenersSweep`）：

```
Ran 89 tests in 4.660s

FAILED (failures=4, errors=4)
```

8 条红，逐条：

| 类 | 用例 | 红的原因 |
|---|---|---|
| `TestPortModel` | `test_save_in_range_persists_and_survives_restart` | 新建 20001 → 409 |
| | `test_chain_requires_a_different_via` | 最后一步真要建 20001 → 409 |
| | `test_update_toggle_and_remove` | 新建 20001 → 409 |
| | `test_save_rolls_back_when_runtime_apply_fails` | 还没走到 apply 就 409 |
| `TestCountryZones` | `test_zero_node_country_drops_the_entry_and_returns_its_port` | 期望 `JP: 20001`，实得 20002 |
| | `test_preview_is_read_only_when_zones_are_off` | 期望 `JP: 20001`，实得 20002 |
| | `test_zone_allocation_skips_manual_ports` | 期望 `HK: 20001`，实得 20002/20003 |
| | `test_binding_is_reused_and_stays_stable` | 绑定口 20050 被外人占 → 分配器换口 |
| `TestListenersSweep` | — | 20814-20820 不在 20000-20031 段，探测又多被 mock，故未红 |

所以「本机 20000-20031 被真实监听时」修前会红的是前 7 条（4 + 3）；
`test_binding_is_reused_and_stays_stable` 只在 20050 被占时红，单独算。

### 反证：修后（同一占口进程还在）

```
host_port_busy(20001)=True host_port_busy(20050)=True
........................................................................................
----------------------------------------------------------------------
Ran 89 tests in 4.687s

OK
```

退出码 0。也就是说这三个类不再问「20000-20099 此刻空不空」；本机那个 mihomo
开着也照跑。

### 还剩哪些只能靠重跑（逐条点名）

这些是**窗口型**残余，不是「已全部解决」。失败时要么带 `_port_was_stolen_note()`
那句人话（「端口 X 在 free_port() 之后被别的进程抢走了……重跑一次」），要么失败信息
里直接是窗口里的口号；判据是「同一个口在探空之后、真正使用之前被别人占了」。

这一族里**最坏的长相不是红，是假绿**：口被抢之后 `save_port_entry()` 先抛「已被别的
进程占用」，那也是 `PoolError`，裸 `assertRaises(m.PoolError)` 照样通过——字段校验
一次没跑，用例却绿了。现在「预期 PoolError」的调用走 `_expect_pool_error()`：认出
「被占」就改抛 `AssertionError` 并带上「重跑一次」那句人话，假绿因此变红；预期成功的
保存走 `_save_entry()`，被抢时失败信息里同样带那句人话（item 107，见文末）。

1. `free_port()` 到断言之间被抢，断言 `LISTENER_NONE`：
   - `TestPickAsksWhoAnswers.test_refuses_a_port_where_nothing_listens`
   - `TestPortOccupancy.test_view_flags_a_listener_that_was_never_created`
   - `TestPortOccupancy.test_probe_says_nobody_listens_instead_of_a_url_error`
   - `TestPortOccupancy.test_reload_reports_who_answers_each_generated_port`
   - `TestCoreSupervision.test_restart_checks_who_answers_on_every_port`
   - `TestListenersSweep.test_our_own_listener_is_ok_and_someone_elses_is_a_problem`
2. `TestPortModel` 的「新建条目」用例：`free_port()` 后、`save_port_entry()` 前被抢 →
   409。点名的有 `test_save_in_range_persists_and_survives_restart`、
   `test_save_rejects_bad_mode_empty_members_and_unknown_nodes`、
   `test_chain_requires_a_different_via`、`test_update_toggle_and_remove`、
   `test_save_rejects_account_pointing_outside_members`、
   `test_save_rolls_back_when_runtime_apply_fails`。
3. `TestCountryZones` 的进程窗口：`free_block()` 只保证注入那一刻整段为空；窗口里
   任何一个口在 `sync_country_zones()` 之前被占，分配就会跳格，精确断言会红：
   `test_members_follow_the_threshold_when_delays_cross_it`、
   `test_zero_node_country_drops_the_entry_and_returns_its_port`、
   `test_turning_zones_off_drops_auto_entries_only`、
   `test_preview_is_read_only_when_zones_are_off`、
   `test_preview_is_read_only_when_zones_are_on`、
   `test_sync_still_clears_auto_entries_after_a_preview`、
   `test_binding_is_reused_and_stays_stable`、`test_bindings_validation`、
   `test_zone_allocation_skips_manual_ports`、
   `test_zone_entries_are_flagged_after_restart`、
   `test_default_settings_bindings_are_replaced_never_mutated`。
   `test_preview_ports_are_the_ports_sync_would_use` 只在「占用在预览与同步之间变化」时
   红（两边共用 `_zone_plan`，同一时刻的占有一致就相等）。
4. 并行两套门禁：两个进程的 `process_range` 窗口按 pid 派生、都从自己起点找第一段
   连续空闲；窗口宽 20、相邻 pid 起点差 37，正常情况下不重叠。只有 pid 差恰好让
   起点回卷撞上、或一端窗口整段被另一端短暂占住时才需要重跑。

### 本轮没动的同族数据口（不是依赖，别误读为遗漏）

`TestPortOccupancy` / `TestCoreSupervision` 里还有 `20006`-`20010`、`20999` 这样的
字面量，但它们**不调 `save_port_entry` 建新条目、也不真探测**（`listener_answer` 被
mock，或探针预算为 0，或那条口是停用/越界条目）。本机 20000-20031 有真实监听时它们
不会红——判据仍见上：运行时碰不碰宿主端口。真改成动态口只会扩大 diff，不值得。

## item 106：唯一文件名只在同一个 pid 命名空间内唯一

> 分支 `fix/pwn-test-unique-name`（从 `origin/master` 128dbd4 切出）。**只改
> `tests/test_api.py` 的这一条用例**（+1 行 `import uuid`）与本文；生产代码、面板、
> 部署件、其它用例一律没动，用例条数不变（657 → 657）。

### 为什么 item 104 不够

item 104 把 `static/pwn-test.png` 换成 `static/pwn-test-<pid>.png`，堵住的是「同一个
pid 命名空间里两套门禁并发」。**但 `os.getpid()` 只在一个 pid 命名空间内唯一。** 本仓库
的 worker 沙箱就是 bwrap（只 `--unshare-pid`，共享网络命名空间），所以：

```
$ bwrap --dev-bind / / --unshare-pid ./.venv/bin/python -c 'import os; print(os.getpid())'
2
$ bwrap --dev-bind / / --unshare-pid ./.venv/bin/python -c 'import os; print(os.getpid())'
2
```

两套门禁各跑在独立 pid 命名空间、共享同一个 checkout 的 `static/` 时，两边算出同一个
`pwn-test-2.png`：先到的 symlink 成功，后到的 `FileExistsError`（`OSError` 子类）被
`except (OSError, NotImplementedError)` 吞成 `skipTest`，而 `run_all.py` 把 SKIP 判红——
红的还是环境，不是改动。

### 结论

**pid 只在同一命名空间内唯一，所以唯一名要带随机后缀。**

改动就两行：`import uuid`，文件名从 `pwn-test-%d.png` 改成
`pwn-test-%d-%s.png % (os.getpid(), uuid.uuid4().hex[:8])`（32 位随机，两套门禁撞名概率
可忽略）。判据一个字没放宽：`static/` 下指向 `/etc/passwd` 的符号链接仍然必须 404；
`os.symlink` 真抛 `OSError`/`NotImplementedError` 仍然 `skipTest`；`finally` 的
`unlink` 仍对 `FileNotFoundError` 容错（#89 那一条保留）。

### 验收（本工作树实测，2026-12-13）

#### a. 确定性撞车反证（同一进程里预造「另一个命名空间刚建好的同名链接」）

```bash
./.venv/bin/python -c '
import os, sys, unittest
sys.path.insert(0, "tests")
p = os.path.join("static", "pwn-test-%d.png" % os.getpid())
os.symlink("/etc/passwd", p)
try:
    import test_api
    r = unittest.TextTestRunner(verbosity=2).run(
        unittest.TestLoader().loadTestsFromName("test_api.TestApi.test_static_rejects_symlink_escape"))
    print("skipped=%d failures=%d errors=%d" % (len(r.skipped), len(r.failures), len(r.errors)))
finally:
    os.unlink(p)
'
```

改前（只有 pid）：

```
... skipped '当前环境不能创建符号链接'
Ran 1 test in 0.502s
OK (skipped=1)
skipped=1 failures=0 errors=0
```

改后：

```
... ok
Ran 1 test in 0.506s
OK
skipped=0 failures=0 errors=0
```

#### b. 真两个 pid 命名空间（bwrap，本沙箱可跑，不是嵌套造出来的）

命名空间 A 先建好「pid-only 版本会用的那个名字」，命名空间 B 再跑这条用例：

```
# A（bwrap --dev-bind / / --unshare-pid）：created in ns pid=2 -> static/pwn-test-2.png
# B（同样 bwrap，独立命名空间）
改前：ns pid=2 skipped=1 failures=0 errors=0   ← 文件已存在，skipTest
改后：ns pid=2 skipped=0 failures=0 errors=0   ← 用随机后缀，同名链接留着也不挡
```

注意改后那一跑里 `static/pwn-test-2.png` 仍然存在（模拟别的门禁留下的残留），照样绿。

#### c. 整套门禁（改动后）

```
$ ./.venv/bin/python tests/run_all.py
Ran 657 tests in 39.330s

OK
mihomo-pool tests: 657/657 passed
exit=0
```

`0 skipped`（`run_all` 只在有 skipped 时才打印那一段）。改动前同一工作树也是 657 条，
**条数不变**。

三条门禁一起：

- `tests/run_all.py`：`657/657 passed`，exit 0；
- `node tools/ui-audit.mjs`：`52 pass / 0 warn / 0 fail · 14 项检查域`，exit 0；
- `node tools/contrast-check.mjs`：`42/42 过 4.5:1`，exit 0。

#### d. 同一 checkout 两套门禁并发

普通并发（`MODE=plain`）连续三轮，两边各跑整套：

```
round 1: A exit=0 657/657 · B exit=0 657/657 · 0 SKIP
round 2: A exit=0 657/657 · B exit=0 657/657 · 0 SKIP
round 3: A exit=0 657/657 · B exit=0 657/657 · 0 SKIP
```

两组各跑在 `bwrap --unshare-pid` 里（`MODE=bwrap`）连续三轮——这正是「两个 pid 命名
空间」的真实形态：

```
round 1: A 657/657 exit=0 | B 654/657 exit=1
round 2: A 657/657 exit=0 | B 654/657 exit=1
round 3: A 656/657 exit=1 | B 654/657 exit=1
```

**这九条红跟本条改动无关，而且不是 SKIP**（`SKIP 不算通过` 横幅 0 次，符号链接用例
在这六次里既没红也没 skip）。红的是本文「还剩哪些只能靠重跑」里点名的那几条窗口型用例：
`test_restart_checks_who_answers_on_every_port`、
`test_our_own_listener_is_ok_and_someone_elses_is_a_problem`、
`test_probe_says_nobody_listens_instead_of_a_url_error`、
`test_reload_reports_who_answers_each_generated_port`。

根因是同一类「pid 只在命名空间内唯一」，但位置在 `tests/portpool.py`：
`_scan_start() = 20200 + (pid * 37) % 799`，两个命名空间算出的都是 `20274`，于是两套
门禁从同一个口开始扫、互抢对方 `free_port()` 探空之后的口：

```
$ bwrap ... --unshare-pid ... portpool._scan_start()   → ns pid=2 _scan_start()=20274
$ bwrap ... --unshare-pid ... portpool._scan_start()   → ns pid=2 _scan_start()=20274
```

反证：把 `tests/test_api.py` 退回 `HEAD`（本条改动全部撤掉）再跑同一组 bwrap 双跑，
`A exit=1 655/657`、失败项同样是
`test_restart_checks_who_answers_on_every_port` /
`test_our_own_listener_is_ok_and_someone_elses_is_a_problem`——说明这批红是既有残余，
不是本条引入的。**`tests/portpool.py` 不在本条边界内（只许改 `tests/test_api.py`），
留给单独一条。**

#### e. 变异反证

把随机后缀去掉（`name = "pwn-test-%d.png" % os.getpid()`），清 `__pycache__`，再跑 a 的
「预造同名链接」：`skipped=1 failures=0 errors=0`（SKIP 判红）。恢复后重跑：
`skipped=0 failures=0 errors=0`。b 的 bwrap 双命名空间同样：变异 `skipped=1`、恢复
`skipped=0`。绿是靠随机后缀，不是靠「正好没有别人用了这个名字」。

### 改了哪些文件

- `tests/test_api.py`：`import uuid`；`test_static_rejects_symlink_escape` 的文件名加
  8 位随机后缀，注释写清「pid 只在同一命名空间内唯一」；
- `docs/plan/test-port-isolation.md`：本节。

## item 107：同一族最后一处是「假绿」

> 分支 `test/gate-false-green`（从 `origin/master` a9ff97d 切出）。只改
> `tests/test_mgr.py` 与本文；生产判据、用例条数都没动（657 → 657）。

### 假绿是怎么长出来的

item 103 把「会真查宿主占用」的数据口换成了 `portpool.free_port()`，但 `free_port()`
只保证**探的那一刻**口是空的。`save_port_entry()` 对新条目的顺序是**先查宿主占用、
再跑字段校验**（`mihomo_mgr.py` 里 `host_port_busy()` → mode → members → via → users），
于是口被抢走时生产代码先抛的是：

```
mihomo_mgr.PoolError: 端口 20200 已被别的进程占用（本池没有这个端口上的条目）：
换个端口，或先停掉占着它的服务
```

它也是 `PoolError`，`with self.assertRaises(m.PoolError)` 照样通过——**字段校验一次
没跑，用例却绿了**。这一族里最坏的长相不是红：红至少有人来看，假绿会把「这一轮验过
了」写进记录。

**反证（修前，本机实测）**：另起进程 monkeypatch `portpool.free_port()`，让它交回一个
本进程已经 `bind+listen` 住的口（等价于「探空之后被抢」，只是确定性地造出来）：

```
HOLDING 20200
host_port_busy(20200) = True

test_save_rejects_bad_mode_empty_members_and_unknown_nodes     ok=True
test_save_rejects_account_pointing_outside_members             ok=True
```

同一次占口下，预期**成功**的那几条倒是红的，但红的信息是产品口径，读起来像产品坏了：

```
test_save_in_range_persists_and_survives_restart   ok=False
    mihomo_mgr.PoolError: 端口 20200 已被别的进程占用（本池没有这个端口上的条目）…
test_update_toggle_and_remove                      ok=False   同上
test_chain_requires_a_different_via                ok=False   停在最后一步要建的那个口上
test_save_rolls_back_when_runtime_apply_fails      ok=False   还没走到 apply 就 409
```

### 现在靠什么把假绿变成红

`tests/test_mgr.py` 里加三个模块级小助手——**只加助手，不加用例、不放宽任何判据**：

- `_expect_pool_error(pool, payload, why)`：替掉「预期 `PoolError`」的裸 `assertRaises`。
  捕获后先看消息里有没有「已被别的进程占用」：有就改抛 `AssertionError`，信息带
  `_port_was_stolen_note(port)` 那句「…重跑一次这条用例即可」；没有就照旧放行；调用
  根本没抛错时同样失败（与 `assertRaises` 等价，另加一句 `why` 说明在验哪条判据）。
- `_save_entry(pool, payload)`：预期成功的保存走它。存下来什么、落不落盘全照旧；只在
  被抢时把同一句「重跑一次」附进失败信息，其它异常原样抛。
- `_stolen_port_assertion(port, exc, what)`：上面两条共用的一句话工厂。

替换的点（判据：**新建条目 + `portpool.free_port()` 拿口**的调用点）：

| 用例 | 走哪个助手 |
|---|---|
| `test_save_rejects_bad_mode_empty_members_and_unknown_nodes` | `_expect_pool_error` ×3 |
| `test_save_rejects_account_pointing_outside_members` | `_expect_pool_error` ×2 |
| `test_chain_requires_a_different_via` | `_expect_pool_error` ×3 + `_save_entry` ×1 |
| `test_update_toggle_and_remove` | `_save_entry` ×2 |
| `test_save_in_range_persists_and_survives_restart` | `_save_entry` ×1 |
| `test_save_rolls_back_when_runtime_apply_fails` | `_save_entry` ×1（外面仍是 `assertRaises(ControllerError)`） |
| `TestPortOccupancy.test_save_new_entry_on_an_occupied_port_is_a_409_and_writes_nothing` | `_save_entry` ×2（`busy` 那一步仍是被测行为，不动） |
| `TestPortOccupancy.test_existing_entry_is_exempt_from_the_occupancy_check` | `_save_entry` ×1 |
| `TestPortOccupancy` 的 `test_view_flags_a_listener_that_was_never_created` / `test_probe_says_nobody_listens_instead_of_a_url_error` / `test_probe_still_runs_when_the_answer_is_unclear` / `test_probe_budget_keeps_the_view_fast` / `test_listener_state_is_null_when_the_core_does_not_answer` / `test_disabled_entry_is_not_probed` / `test_skipped_entry_is_not_probed_even_if_the_port_is_free` | `_save_entry` ×1 或 ×n |

**故意没换的** `assertRaises(m.PoolError)`：「被占」本身就是被测行为的那几处
（`p.save_port_entry({"port": busy, ...})`、`host_port_busy` 被 mock 成 `True` 时新建
别人的口、国家分区条目的「不能手改」、`p.pick()` 的几处）。它们要的不是字段校验，套
助手反而是把判据放宽。

### 反证：修后（同一个占口进程还在）

```
HOLDING 20200
host_port_busy(20200) = True

test_save_rejects_bad_mode_empty_members_and_unknown_nodes     ok=False
    AssertionError: 端口 20200 在 portpool.free_port() 之后被别的进程抢走了：
    这不是 listener 判据坏了，重跑一次这条用例即可（这一条要验的是字段口径，
    不是宿主占用；原始报错：端口 20200 已被别的进程占用（本池没有这个端口上的条目）…）
test_save_rejects_account_pointing_outside_members             ok=False   同上
```

预期成功的四条也换成了同一句人话：

```
test_save_in_range_persists_and_survives_restart   ok=False  …重跑一次这条用例即可（这一条要验的是能存下来；…）
test_update_toggle_and_remove                      ok=False  同上
test_chain_requires_a_different_via                ok=False  停在 _expect_pool_error
test_save_rolls_back_when_runtime_apply_fails      ok=False  停在 _save_entry
```

### 变异反证

把这两条字段校验用例改回裸 `assertRaises(m.PoolError)`（助手原样留着），同一个占口
进程下再跑一遍：

```
test_save_rejects_bad_mode_empty_members_and_unknown_nodes     ok=True
test_save_rejects_account_pointing_outside_members             ok=True

反证不成立：…test_save_rejects_bad_mode_empty_members_and_unknown_nodes：口被占着却通过了——假绿还在
反证不成立：…test_save_rejects_account_pointing_outside_members：口被占着却通过了——假绿还在
--expect red 下 exit=1
```

即「修后必须红」这条判据本身有效：改回裸 `assertRaises` 它立刻红。清 `__pycache__`、
恢复助手（md5 与改前一致）后重跑：`ok=False`，带「重跑一次」，exit=0。

### 门禁（本轮实测）

```
$ ./.venv/bin/python tests/run_all.py
Ran 657 tests in 38.633s

OK
mihomo-pool tests: 657/657 passed          # 0 skipped；条数与改动前一致
exit=0

$ node tools/ui-audit.mjs
52 pass / 0 warn / 0 fail  ·  14 项检查域
ui-audit: OK
exit=0

$ node tools/contrast-check.mjs
42/42 过 4.5:1
exit=0
```

### 改了哪些文件

- `tests/test_mgr.py`：三个助手 + 上表那些调用点；用例条数不变（657 → 657）。
- `docs/plan/test-port-isolation.md`：本文（并在「还剩哪些只能靠重跑」补了「最坏的长相
  是假绿 / 现在靠什么变成红」）。
- `tests/portpool.py` 的注释没动：`free_port()` 的「不保证」本来就是对的，这一轮补的
  是消费端的判据，不是它的保证。
