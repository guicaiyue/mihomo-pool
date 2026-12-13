# item 108：门禁端口池的「唯一」只在一个 pid 命名空间内成立

## 这一条修什么

`tests/portpool.py` 的候选起点原来是 `_scan_start() = 20200 + pid * 37 % 799`，
`free_port()` / `free_ports()` / `free_block()`（`process_range()` 走它）全部从这条
起点向上扫。bubblewrap `--unshare-pid` 下两个门禁进程的 `os.getpid()` 都是 2，起点
都是 20274，候选序列完全相同：

```
$ for i in 1 2; do bwrap --dev-bind / / --unshare-pid ./.venv/bin/python -c \
    'import os,sys,itertools; sys.path.insert(0,"tests"); import portpool; \
     print("pid=%d scan_start=%d first5=%s" % (os.getpid(), portpool._scan_start(), \
           list(itertools.islice(portpool._candidates(), 5))))'; done
pid=2 scan_start=20274 first5=[20274, 20275, 20276, 20277, 20278]
pid=2 scan_start=20274 first5=[20274, 20275, 20276, 20277, 20278]
```

`free_port()` 只保证「探的那一刻空着」。两套门禁各在自己的 pid 命名空间、共享
网络命名空间和同一棵 checkout 并发跑时，会把同一批口发给各自的窗口型用例，谁先
真用就撞谁——红的是窗口型用例，读起来却像改动坏了。

判据不是「按 pid 派生得更好一点」，而是：**唯一性的适用范围是共享同一份网络
命名空间的进程集合**。所以这轮让并发进程真正协调，而不是换一个更好的起点。

## 机制：一段一把 flock

- `20200-20998` 按 100 个一段切成 8 段（最后一段 `20900-20998` 是 99 个）：
  `20200-20299`、`20300-20399`、……、`20800-20899`、`20900-20998`。
  候选口不越出 `20000-20999`，也不动 `20000-20099` 数据口和 `20999` 越界数据口。
- 进程第一次要口时（`claim()`）在 checkout 的 `runtime/.portpool-claims/` 里按段序
  **非阻塞** `flock` `seg-00.lock`、`seg-01.lock`……；拿不到就试下一段。段锁 fd
  故意不关，活到进程结束，`flock` 随进程退出自动释放——崩掉的进程不会永久占段。
- 拿到段后，`_candidates()` 只在该段内从段首向上扫；`free_port()` / `free_ports()` /
  `hold()` / `hold_pair()` / `free_block()` / `process_range()` 全部走这一段。
  单进程（CI）拿第一段 `20200-20299`，行为与以前一样（只是起点落到段首）。
- 段内扫完都不空就抛 `PortPoolError`，说清「本段 X-Y 里扫了 N 个候选口都不空……
  可能是宿主占用……不会越到别的段」。不做「偷偷扫到别人的段」，那等于把协调取消。
- 8 段全被占时也是明确失败（并发门禁太多 / 旧进程还占着段锁），不退回挤同一段。
- `MPOOL_PORTPOOL_DEBUG=1` 时向 stderr 打印一行认领段和每个发出去的口，默认完全
  静默、不改变任何行为。这就是验收里「端口集合交集为空」的直接证据来源。

`free_port()` 的 docstring 保留并说清了残余窗口：这一轮消灭的是**自家门禁之间**
的互抢，不是整个宿主；宿主上不属于门禁的进程仍然可能在探空之后、真用之前把口抢走，
那时只能重跑（失败信息里仍带 `_port_was_stolen_note()` 那句人话）。

锁文件留在 `runtime/.portpool-claims/`（`.gitignore` 已挡），每段一个文件、内容为空；
不删除——锁是 flock 在 inode 上的，删了反而会制造「删除瞬间两个进程各锁一个 inode」的
空档。

## 验收证据

### a. 父提交（`origin/master` 5f1bab4）并发跑整套会红

同一 checkout（改动前的 `tests/portpool.py`），`bwrap --dev-bind / / --unshare-pid`
各起一套 `tests/run_all.py`，每套 684 条：

| 轮次 | A | B |
|---|---|---|
| 父提交归档树，第 1 轮 | 684/684 exit=0 | **680/684 exit=1** |
| 父提交归档树，第 2 轮 | 684/684 exit=0 | **681/684 exit=1** |

两轮 B 都红。失败项就是 item 里点名的那一族窗口型用例（每轮谁先真用谁占便宜，
失败集合在下面四条里浮动）：

```
FAIL: test_restart_checks_who_answers_on_every_port (test_mgr.TestCoreSupervision...)
FAIL: test_our_own_listener_is_ok_and_someone_elses_is_a_problem (test_mgr.TestListenersSweep...)
FAIL: test_probe_says_nobody_listens_instead_of_a_url_error (test_mgr.TestPortOccupancy...)
FAIL: test_reload_reports_who_answers_each_generated_port (test_mgr.TestPortOccupancy...)
```

失败信息里能直接看到「探空的口被别人用了」，不是 SKIP，也不是别的判据：

```
AssertionError: 'ok' != 'none'
 : 端口 20276 在 portpool.free_port() 之后被别的进程抢走了：这不是 listener 判据坏了，重跑一次这条用例即可
AssertionError: 'foreign' != 'none'
 : 端口 20279 在 portpool.free_port() 之后被别的进程抢走了：……
AssertionError: {20275: 'foreign'} != {20275: 'foreign', 20276: 'none'}
```

确定性旁证就是上面那段两个 bwrap 子进程都打印 `scan_start=20274`、前 5 个候选
完全相同的输出（与概率无关，两个 pid 命名空间里 pid 都是 2）。

### b. 修后：bwrap 双跑 3 轮 + 普通并发 3 轮

每套 694 条（父提交 684 + 新增 10 条），两边都 `exit 0`、无 SKIP。`A` / `B` 的「认领段」
与「用过的口」由 `MPOOL_PORTPOOL_DEBUG=1` 的 stderr 统计（`claim segment=`、
`use port=`）：

| 模式 | 轮次 | A 认领段 / 用过的口 | B 认领段 / 用过的口 | 交集 |
|---|---|---|---|---|
| bwrap | 1 | `20200-20299` / 24 个（20200-20223） | `20300-20399` / 26 个（20300-20325） | ∅ |
| bwrap | 2 | `20200-20299` / 24 个（20200-20223） | `20300-20399` / 36 个（20300-20335） | ∅ |
| bwrap | 3 | `20300-20399` / 36 个（20300-20335） | `20200-20299` / 24 个（20200-20223） | ∅ |
| 普通 | 1 | `20300-20399` / 33 个（20300-20332） | `20200-20299` / 24 个（20200-20223） | ∅ |
| 普通 | 2 | `20300-20399` / 34 个（20300-20333） | `20200-20299` / 24 个（20200-20223） | ∅ |
| 普通 | 3 | `20300-20399` / 24 个（20300-20323） | `20200-20299` / 24 个（20200-20223） | ∅ |

每轮每边都是 `694/694 passed`、`exit=0`、`skipped=0`；每边用到的口都落在自己认领
的段内（分析脚本逐轮断言，没有「段外口」）。这不是「没红所以没撞」：两边的认领段
本身就不同，且实际发出去的口集合交集为空。

> 同族外的一次观察（不在本 diff 范围）：普通并发里另一组 3 轮中有 1 轮 B 红了一条
> `test_docker.TestSmokeDecidesLikeTheDeployCheck`（680/681，当时基线 681 条）。原因是
> `deploy/docker-smoke.sh` 把 `/health` 写在固定的 `/tmp/smoke-health.json`，两套
> 门禁同时跑那个用例时会看到空的/半写的文件；该用例不碰 `portpool`，占了哪个段都
> 一样，`deploy/` 属于本轮「生产代码不动」的边界。重跑那 3 轮全绿（上表普通并发）。
> 记在这里，免得下一位把这条 flake 当成端口隔离又坏了的证据。

### c. 新增用例（`tests/test_portpool.py`）在父提交上红

10 条用例，覆盖：

- 两个独立子进程（一个套 bwrap、一个不套）并发认领，段不同、发出的口不同；
- 两个 bwrap 子进程（pid 相同）认领段仍不同；
- 两个并发进程的 `_scan_start()` / 首个候选不同（这条只用父提交上也有的接口，
  在父提交上的失败信息是 `AssertionError: 20274 == 20274`，不是「接口不存在」）；
- 段正好铺满 `20200-20998`、不重叠、不含 20999；
- `_candidates()` / `process_range()` / `free_ports()` / `hold_pair()` 都不越段；
- 段里 100 个口全被占时抛 `PortPoolError`，报「本段 X-Y」「可能是宿主占用」
  「不会越到别的段」，列出的口全部在本段内；
- 单进程直接拿第一段 `20200-20299`；
- 认领进程退出后段锁自动释放；
- `MPOOL_PORTPOOL_DEBUG=1` 打印认领段与发出去的口，默认完全静默。

父提交上（把同一个测试文件放进父提交归档树跑）：

```
Ran 10 tests in 0.309s

FAILED (failures=7, errors=3)
exit=1
```

修后同一个文件：`Ran 10 tests ... OK`。

段锁/报错都在 `runtime/.portpool-claims/`，每个认领目录只在测试自己的临时树里出现；
用例不占用真实段（「段内占满」用 `127.0.0.2`，只借本进程已经认领的那一段，不挡
`127.0.0.1` 上的其他探口）——第一版真的用 `127.0.0.1` 占满一段，结果把另一套
门禁的探口也饿死了，红得与判据无关；这也是并发双跑 3 轮能一直绿的一部分。

父提交的 `tests/portpool.py` 没有 `claim()` / `_segments()`，前三个 scope 用例因此
是 `ERROR`（`AttributeError`）；协调、起点、单进程、debug 等 7 条是 `FAIL`。
`run_all.py` 的 `modules` 列表只加了一个 `"test_portpool"` 字符串。

### d. 三套门禁（修后，本工作树）

```
$ .venv/bin/python tests/run_all.py
Ran 694 tests
mihomo-pool tests: 694/694 passed      exit=0   （0 skipped）

$ node tools/ui-audit.mjs
52 pass / 0 warn / 0 fail  ·  14 项检查域    exit=0

$ node tools/contrast-check.mjs
42/42 过 4.5:1                                exit=0
```

改前 684/684；改后 694/694。没有放宽任何判据，没有新增写死端口号（测试里唯一的
固定地址是 `127.0.0.2`，用于让「段内占满」不干扰别的门禁的 `127.0.0.1` 探口；
端口号仍来自 `portpool` 的段）。

## 边界与没做的事

- **只协调同一棵 checkout**：认领目录是 `<checkout>/runtime/.portpool-claims`。
  这一条 item 的现场是同一 checkout 的两套门禁。跨 checkout 的并发由
  [item 119](portpool-cross-checkout.md) 接：没有共享锁，改为把起始段与段内起点
  都从 checkout 绝对路径哈希派生来错开——那一半是概率，同一 checkout 这一半仍是锁给的确定性质。
- **不是整个宿主的互斥**：宿主上本来占着段内口的服务会被跳过；整段都被占时明确
  失败，不会越段。`free_port()` 探空之后仍可能被宿主进程抢走（残余窗口见上）。
- **并发门禁超过 8 套**会明确报「8 段都被认领了」，而不是退回挤同一段。加段宽/段数
  是常量层面的调整，不在本轮。
- **测试里的 bwrap 分支有环境回退**：本机实测两层 pid 命名空间里再并发起两个
  bwrap 会卡住（单个可以），而门禁双跑时门禁进程本身已经在 `--unshare-pid` 里
  （pid 都是 2）。所以测试在「当前进程已经在 pid 命名空间里」时用普通子进程，
  「段不同」照样成立；本机正常跑门禁 / 单独跑本测试时走真正的 bwrap 分支。
  门禁级 bwrap 双跑（b 表）才是 pid 命名空间同 pid 的现场证据。

## 改了哪些文件

- `tests/portpool.py`：段划分 + `claim()` flock 认领 + 全路径段内扫描 +
  `PortPoolError` 说明 + `MPOOL_PORTPOOL_DEBUG` 诊断；`free_port()` 的残余窗口说明。
- `tests/test_portpool.py`（新增）：上面 10 条用例。
- `tests/run_all.py`：`modules` 列表加 `"test_portpool"`（一个字符串）。
- `docs/plan/portpool-claims.md`：本文。

生产代码（`server.py` / `mihomo_mgr.py` / `static/` / 部署脚本）一个字没动；
没新增写死端口号；`docs/plan/test-port-isolation.md`、`tests/test_mgr.py`、
`tests/test_api.py`、`README.md` 都没碰。
