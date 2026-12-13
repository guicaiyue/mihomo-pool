# item 119：段锁只在一棵 checkout 内协调，跨 checkout 靠路径哈希错开

## 这一条修什么

item 108 的修法是在 `<checkout>/runtime/.portpool-claims/` 里按段 `flock`，`tests/portpool.py`
的 `ROOT` 是**当前这棵 checkout**。于是两棵不同 checkout（两个 worker 各自的 worktree、
或核 PR 时从 GitHub 另拉的干净 clone）各有各的认领目录：两个进程都认领第 0 段
`20200-20299`、都从段首往上扫——候选序列完全相同，和修之前按 pid 派生撞的是同一个现场。

这台机器上真实的并发正是不同 checkout：**段锁一个都挡不住**。

## 为什么不能再放一把锁

协调（锁、认领）需要共享可写状态。本轮逐个实测了宿主级共享目录：

| 位置 | 结果 |
|---|---|
| `/tmp` | 可写，但是**本沙箱自己的 tmpfs**，上一次 bash 调用写的文件下一次就没了 |
| `/dev/shm` | 可写，但也是私有的 |
| `$HOME/.cache` | 不可写（denied） |
| `/run/user/$(id -u)` | 不可写（denied） |
| 别的 checkout | 互不可写 |

所以「再找一个共享目录放锁文件」这条路在这台机器上走不通：**跨 checkout 只能让两个
进程的扫描序列几乎必然不同，不能靠协调**。

`pid` 不行（两个 bwrap 都是 2），随机数只能「有时」错开；**这一棵 checkout 的绝对路径
哈希**最合适：跨 checkout 必不同、同一 checkout 内必相同、可复现可断言。

## 机制

- `_derived(root=None)` = `sha1(root or ROOT)` 的前 16 字节：前 8 字节 → 起始段号
  （`% 段数`），接着 8 字节 → 段内偏移（`% 段宽`）。
- `_segment_plan()` 按起始段号把段**环形重排**：先试哈希那一段，拿不到再往后绕一圈。
  段锁语义一个字没改——`flock` 仍是非阻塞、拿不到就试下一段；变的只是**先试哪一段**。
- `_candidates()` / `bind()` / `hold_pair()` / `free_block()`（`process_range()` 走它）
  都从「段首 + 派生偏移」起、环形扫完本段，**绝不越段**。
- 同一棵 checkout 的两个进程派生出的起点**相同**，仍是段锁把它们分开（确定性质）；
  两棵不同的 checkout 派生出的起点不同（概率性质，见下）。

## 哪一半确定、哪一半是概率

| | 同一棵 checkout | 两棵不同 checkout |
|---|---|---|
| 协调手段 | `runtime/.portpool-claims/` 里的段锁 | 无（没有共享可写状态） |
| 结果 | **确定不撞**：同一时刻两个进程不会拿同一段 | **错开**：起始段与段内起点由路径哈希派生，几乎必然不同 |
| 残余风险 | 无（锁的语义没变；进程崩了 flock 自动释放） | ① 约 1/900 派到同一段同一偏移；② 宿主上不属于门禁的进程占着候选口；③ `free_port()` 探空到真用之间的窗口 |

**别把「同一台机器可以并发跑」读成「任何两套都安全」**：同一棵 checkout 是确定的，
跨 checkout 是概率的。门禁要的是「自己两套不互相打断」，这一条把跨 checkout 从
「必然撞」降到「几乎必然错开」，剩下的概率部分只能靠重跑，逐条列在
[test-port-isolation.md 的「item 103」一节](test-port-isolation.md#item-103数据口不再依赖-20000-20099-此刻空闲)。

## 验收证据

### a. 父提交 `74f23c8` 上红（红的是一行为，不是「接口不存在」）

把本轮的 `tests/test_portpool.py` 放进 `74f23c8` 的 `git archive` 树里跑（行为断言
那两条先红；新增派生接口的两条在父提交上是 `ERROR`，因为接口本来就不存在）：

```
ERROR: test_derivation_depends_only_on_the_checkout_path
ERROR: test_segment_plan_is_a_ring_from_the_derived_segment
FAIL: test_two_checkouts_claim_different_segments_and_scan_from_different_ports
AssertionError: 0 == 0 : 两棵 checkout 都认领了第 0 段：跨 checkout 完全没错开
FAIL: test_two_checkouts_have_different_segment_order_and_offset
Ran 14 tests in 1.446s
FAILED (failures=2, errors=4)
returncode=1
```

直接看两棵不同 checkout 的派生（各自有自己的 `runtime/`，同一对临时目录换模块跑）：

```
父提交 74f23c8：
  checkout A -> segment=0 第一个候选=20200
  checkout B -> segment=0 第一个候选=20200
修后：
  checkout A -> segment=0 order3=[0, 1, 2] 第一个候选=20245
  checkout B -> segment=7 order3=[7, 0, 1] 第一个候选=20917
```

### b. 并发实验用到的三棵 checkout 的派生值

每棵 checkout 是从本工作树各拷一份（不含 `runtime/`），各有自己的
`runtime/.portpool-claims`，共享同一个网络命名空间——就是「两个 worker 的 worktree
或干净 clone 同时跑门禁」的现场。

| checkout | 段序起点 | 段内偏移 | 认领段 | 段序前 3 段 | 第一个候选 |
|---|---|---|---|---|---|
| `runtime/xck/a` | 0 | 69 | 0（`20200-20299`） | `[0, 1, 2]` | 20269 |
| `runtime/xck/b` | 2 | 45 | 2（`20400-20499`） | `[2, 3, 4]` | 20445 |
| `runtime/xck/same` | 7 | 93 | 7（`20900-20998`） | `[7, 0, 1]` | 20993 |

### c. 两棵不同 checkout 并发跑整套 6 轮：冲突 0 次

两边都 `MPOOL_PORTPOOL_DEBUG=1`，从 stderr 的 `claim segment=` / `use port=` 收集
「认领段」与「实际发出去的口集合」，逐轮比对：

| 轮次 | A 认领段 / 口数 | B 认领段 / 口数 | 口集合交集 | 两边结果 |
|---|---|---|---|---|
| 1 | 0 `20200-20299` / 28 | 2 `20400-20499` / 26 | ∅ | 703/703、exit 0 |
| 2 | 0 `20200-20299` / 29 | 2 `20400-20499` / 27 | ∅ | 703/703、exit 0 |
| 3 | 0 `20200-20299` / 27 | 2 `20400-20499` / 26 | ∅ | 703/703、exit 0 |
| 4 | 0 `20200-20299` / 27 | 2 `20400-20499` / 26 | ∅ | 703/703、exit 0 |
| 5 | 0 `20200-20299` / 27 | 2 `20400-20499` / 26 | ∅ | 703/703、exit 0 |
| 6 | 0 `20200-20299` / 28 | 2 `20400-20499` / 26 | ∅ | 703/703、exit 0 |

**冲突次数 0**（6 轮交集都是空集，没有偶发）。每轮两边 0 skipped，发出去的口全部落在
自己认领的段里（逐轮断言，没有「段外口」）。第 1 轮的原始口集合：

```
A: 20268-20293 20295 20296（28 个，全在第 0 段）
B: 20427 20428 20445-20468（26 个，全在第 2 段）
```

实验期间宿主上还有别的 worker 的门禁在监听 `20200-20203`（在另一份 pid 命名空间里，
本沙箱 `pgrep` 看不到、`ss -ltn` 看得到）：两边都跳过了它，既没撞它，也没把它算进
自己的口集合——这就是「宿主上不属于门禁的进程」这条残余风险的原样。

### d. 同一棵 checkout 并发 3 轮：仍是 0 撞

同一棵 checkout 上两套整套同时跑。两边的**路径派生起点相同**（第 7 段、偏移 93）；
是段锁把后起的那个分到了环上下一个可拿的段——这一半不看哈希、不看 pid：

| 轮次 | A 认领段 / 口数 | B 认领段 / 口数 | 口集合交集 | 两边结果 |
|---|---|---|---|---|
| 1 | 0 `20200-20299` / 31 | 7 `20900-20998` / 29 | ∅ | 703/703、exit 0 |
| 2 | 7 `20900-20998` / 30 | 0 `20200-20299` / 31 | ∅ | 703/703、exit 0 |
| 3 | 7 `20900-20998` / 29 | 0 `20200-20299` / 30 | ∅ | 703/703、exit 0 |

### e. 门禁三条（本工作树，0 skipped）

```
$ env -u http_proxy -u https_proxy -u all_proxy .venv/bin/python tests/run_all.py
Ran 703 tests in 53.939s
OK
mihomo-pool tests: 703/703 passed            exit=0（无 skipped）

$ node tools/ui-audit.mjs
52 pass / 0 warn / 0 fail  ·  14 项检查域    exit=0

$ node tools/contrast-check.mjs
42/42 过 4.5:1                               exit=0
```

### f. 变异两处各自红（判据是 `subprocess.run(...).returncode`）

哈希换成 `os.getpid()`（`_derived` 直接返回 `os.getpid()`）：

```
returncode=1
FAIL: test_derivation_depends_only_on_the_checkout_path
AssertionError: (6, 6) == (6, 6) : 两棵 checkout 派生出了同一个 (段序起点, 段内偏移)…
FAIL: test_two_checkouts_claim_different_segments_and_scan_from_different_ports
AssertionError: 2 == 2 : 两棵 checkout 都认领了第 2 段：跨 checkout 完全没错开
Ran 14 tests in 2.152s
FAILED (failures=5)
```

段序改回固定从第 0 段开始（`_segment_plan` 直接返回 `_segments()`）：

```
returncode=1
FAIL: test_derivation_depends_only_on_the_checkout_path
AssertionError: 0 == 0 : 两棵 checkout 从同一段起扫：段序没有按路径派生
FAIL: test_segment_plan_is_a_ring_from_the_derived_segment
FAIL: test_two_checkouts_claim_different_segments_and_scan_from_different_ports
AssertionError: 0 == 0 : 两棵 checkout 都认领了第 0 段：跨 checkout 完全没错开
Ran 14 tests in 2.273s
FAILED (failures=5)
```

两处变异都在 `finally` 里恢复源码，判红绿用 `subprocess.run(...).returncode`，没接
shell 管道；跑之前清 `__pycache__`、子进程一律 `python -B`。

## 改了哪些文件

- `tests/portpool.py`：`_derived()` / `_segment_plan()` / `_offset()`，段序与段内起点
  改由路径哈希派生；段锁语义不变。
- `tests/test_portpool.py`：新增 `TestCrossCheckoutDerivation`（两棵临时 checkout 的
  起始段 / 第一个候选 / 段序前 3 段 / 段内偏移互不相同），保留同一 checkout 并发的
  确定性用例；单进程用例改为「拿路径派生的那一段」。
- `README.md`：门禁段那句「同一台机器可以同时跑两套」收窄成「同一 checkout 确定 /
  跨 checkout 错开」。
- `docs/plan/portpool-claims.md`：边界一节指向本文。

生产代码（`server.py` / `mihomo_mgr.py` / `static/` / `deploy/`）一个字没动；没动 CI
workflow，没碰 `configs/`，没引入新依赖。
