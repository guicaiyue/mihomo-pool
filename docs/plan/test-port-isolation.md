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
- 没有改生产代码、`deploy/`、compose、版本号；没有合并 master。
- CI：`gate` 已过（PR checks）；`docker.yml` 的 PR `paths` 不含 `tests/`、`docs/`，
  build 不会自动触发，本轮手动 `workflow_dispatch` 跑过 build + 冒烟并通过
  （`publish=false`，deploy 跳过）。本机证据如上。
