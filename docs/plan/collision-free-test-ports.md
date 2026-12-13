# 门禁用例不再绑固定端口（同一台机器上可以并发跑两套）

## 怎么发现的

不是从代码里看出来的，是从「红得不合理」看出来的：同一套 `tests/run_all.py` 在 CI 的
隔离 runner 上全绿，在这台机器上却频繁红在这几条：

```
tests/test_mgr.py::TestPortOccupancy        OSError: [Errno 98] Address already in use
tests/test_mgr.py::TestListenersSweep       OSError: [Errno 98] Address already in use
tests/test_mgr.py::TestPickAsksWhoAnswers   _FakePeer(20023, …) bind 失败
tests/test_api.py::TestApi.pick             端口 20096 已被别的进程占用
```

同一时刻 `ss -ltnp` 里能看到 20023 / 20024 / 20094 / 20096 被**另一个 worker 正在跑的
门禁**占着——不是产品服务，是上一轮用例的 `_FakePeer` / `_AnsweringPort`。于是「红」
既可能是改动坏了，也可能是跟别人撞了，本地复跑不再可信。

改动前后都用同一台机器实测过：

| 场景 | 结果 |
|---|---|
| 旧代码（rebase 前的 6f8fa10），单跑 | `Ran 611 tests`，`FAILED (failures=2, errors=3)`，`606/611 passed`，全是 Errno 98 / 端口被占 |
| 旧代码（同上），同一工作树同时跑两套 | A：`607/611`（2 failures + 2 errors，Errno 98 ×2）；B：`FileNotFoundError: runtime/local.json.tmp -> runtime/local.json` |
| rebase 后的 master（c788ae3，item 98/97 已合）基线 | `632/632 passed`，38.1s |
| 新代码，单跑 | `632/632 passed`，38.9s |
| 新代码，同时跑两套 | 两套都 `632/632 passed`，各约 38s |
| 新代码，先占住旧固定口 20021 / 20095 / 20099 再单跑 | `632/632 passed` |
| 新代码，先占住动态段的第一个候选 20101 再单跑 | `632/632 passed`（工具自动换下一个） |

用例条数：6f8fa10 上是 611；rebase 到 c788ae3 后是 632（master 上的 item 98/97 新增
21 条，与本轮无关）。本轮没有增删用例，所以以 rebase 后的 master 为基线，改动前后
都是 **632**。

第二行还暴露了另一处共享写：`import server` 时 `Pool.__init__` 会重写
`runtime/local.json` 与 `runtime/secret`，而 `_write_state_text` 的临时文件名固定是
`<path>.tmp`。两个进程同时 import 就会一个把 tmp rename 掉、另一个 ENOENT。它和端口
无关，但同样让「同一工作树并发跑两套门禁」不成立，所以这轮一起收了（见下面「第二处
共享写」）。

## 改了哪些地方（只换「口从哪来」，判据一条没动）

新增 `tests/porthelp.py`：

1. **按进程认领一段端口**：每个门禁进程在 `_BAND_RANGES` 里挑一段没被占的，在段首
   `bind + listen` 并一直拿着（守门口）。并发的另一个门禁进程认领时会撞上它，自动换
   下一段。段从 20100 起，故意避开用例里当**数据**用的 20000-20010 / 20050 /
   20094-20099 / 20811-20820 / 20999。
2. **`free_port()`**：在段内按顺序真 `bind + listen` 一次来判空闲，撞了就换下一个
   候选；全撞了抛 `PortUnavailable`，报出范围和**试过哪些口**（错误信息里带 errno）。
3. **`free_range(n)`**：给「范围内的第一口必须空着、第二口要能分出去」这种用例找一段
   连续号（例如国家分区「占住第一口 → 分配落到第二口」）。

各处的用法：

| 文件 / 脚手架 | 以前 | 现在 |
|---|---|---|
| `test_mgr.py::_FakePeer`（`TestPickAsksWhoAnswers`） | 20021 / 20023 / 20024 / 20025 | 每个用例 `porthelp.free_port()`，断言用 `port` 变量 |
| `test_mgr.py::TestCoreSupervision._foreign_peer` | 22102（`port_range=(22101,22199)`） | 动态口；`port_range` 回到 `m.DEFAULT_PORT_RANGE` |
| `test_mgr.py::TestPortOccupancy._occupied` | 20000 / 20050 / 20097 / 20098 | `free_port()` / `free_range()`，断言跟着变量走 |
| `test_mgr.py::TestPortOccupancy._socks_listener` | 20001 / 20003 / 20095 | `free_port()` |
| `test_mgr.py::TestPortOccupancy._our_listener` | 20001 / 20005 / 22101 | `free_port()` |
| `test_mgr.py::TestListenersSweep._answering` | 20811 / 20812 | `free_port()` |
| `test_api.py::_AnsweringPort`（`FakePool.pick` 那组端到端） | 20094 / 20096 | `free_port()` |
| `test_api.py` 三处 `holder.bind(("0.0.0.0", …))` | 20095 / 20097 / 20098 | `free_port()` |
| 已经用 `bind(("127.0.0.1", 0))` 的 `_listen()` / HTTP server | 0 | 不动（内核分配临时口，本来就安全） |

`TestListenersSweep` 里 20813-20820、`test_api` 里 20000-20002 这些号保留为**数据**：
它们是端口条目 / 路由 payload 里的内容，用例从不拿它们 `bind`（见下面 grep 清单）。

### 端口语义保住了

- **故意越界**的号一个没动，也一个都没有 `bind`：`19999`（国家绑定越界）、`21000`
  （端口列表越界）、`20999`（把范围改小成 `(20000, 20998)` 后让旧条目越界）、
  `18999`（`/api/v1/portentries/save` 的路由校验）。它们是判据的一部分。
- **段内**的用例（国家分区「分配必须落在范围内」、`host_port_busy` 必须能在
  `0.0.0.0:port` 上看到真实监听）仍然用段内号码：`free_port()` 给的候选都在
  `20000-20999` 内，`free_range()` 给的连续段也在段内。
- **`0.0.0.0`** 的语义没变：`_occupied` / `_socks_listener` / `_our_listener` /
  `_answering` / `_foreign_peer` / `holder.bind` 仍然绑 `0.0.0.0`（模拟宿主上别人的
  服务），只是端口动态取；`_FakePeer` / `_AnsweringPort` 仍然绑 `127.0.0.1`
  （模拟「这个口上的应答者」在回环上）。
- `FakePool` 里 `port == 20099` 的魔法分支换成了「台账里登记过的端口」：
  `entry_ports` / `disabled_entry_ports` 两个属性；用例要「不存在的口」时由
  `unregistered_port()` 从范围内推一个没登记的号，不再写死数字。

### 为什么不用 mock

这组用例的全部价值就是**真 socket**：`host_port_busy` 要真看到别人的监听、
`listener_answer` 要真收到 `05 00` / HTTP 400、`port_entries_view` 要真判断「这个口上
是谁在应答」。把这些 mock 成「假装 busy / 假装 foreign」，红绿就不再证明产品行为。
这一轮只改了「端口号从哪来」，脚手架仍然自己 `socket()`、`bind`、`listen`、`accept`，
没有 mock 掉任何一个被测函数。`port=0` 也不行：这些用例要的是「这个**具体的**号上有没有
人应答」，内核临时发一个号就丢掉了这层语义。

## 第二处共享写：`import server` 的 `runtime/` 状态

`tests/run_all.py` 在**加载测试模块**这一小段给 `Pool._write_state_text` /
`_write_state_bytes` 套了一把跨进程文件锁（`runtime/.state-write.lock`，同一工作树的
两套门禁共用）。原因：`Pool.__init__` 每次都会重写 `runtime/local.json` 与
`runtime/secret`，临时文件名固定是 `<path>.tmp`；两个进程同时写，先完成的把 tmp
rename 掉，后一个就 ENOENT。锁只在 import 期间生效，import 完立刻还原——用例真正
跑起来时产品实现一个字节都没变（`test_a_failed_save_leaves_the_previous_file_intact`
仍然盯着 `<path>.tmp` 这个实现细节）。锁文件在 `runtime/` 里，已被 `.gitignore` 挡住。

## grep 清单

```
$ grep -rn '\.bind((' tests/*.py
tests/porthelp.py:81:            sock.bind((addr, port))          # 动态候选
tests/porthelp.py:102:            sock.bind(("0.0.0.0", lo))      # 段首守门口（动态段）
tests/test_api.py:251:        self.sock.bind(("127.0.0.1", port))  # 动态
tests/test_api.py:679:            holder.bind(("0.0.0.0", busy))   # 动态
tests/test_api.py:722/764/798:    holder.bind(("0.0.0.0", port))  # 动态
tests/test_api.py:1112/1122:      srv_sock.bind(("127.0.0.1", 0))  # 内核分配
tests/test_listeners_watch.py:486: sock.bind(("127.0.0.1", 0))     # 内核分配
tests/test_mgr.py:312:            srv.bind(("127.0.0.1", port))    # `_listen(port=0)` 的默认值
tests/test_mgr.py:322:            srv.bind(("127.0.0.1", 0))        # 内核分配
tests/test_mgr.py:1947:           self.sock.bind(("127.0.0.1", port))  # 动态
tests/test_mgr.py:2709/3702/3808/4116/4346: srv.bind(("0.0.0.0", port))  # 动态
tests/test_panel_js.py:2145/2152:  s.bind(("127.0.0.1", 0))        # 内核分配
```

结论：**没有任何用例再 `bind` 一个写死的 20xxx 口**。测试里还剩的固定 20xxx 都是
**数据**，从不 bind：

| 号 | 用在哪 | 为什么留着 |
|---|---|---|
| `20000-20010`、`20050`、`20005` | `TestCountryZones` / `TestPortOccupancy` 的条目与分配断言 | 端口分配算法就是「从范围第一口开始」；改成随机号会把判据换掉 |
| `20811-20820` | `TestListenersSweep` 的条目 payload | 只在假条目 / 假回执里出现；真正要 bind 的 20811/20812 已换成动态口 |
| `20998` / `20999` | 把 `port_range` 收小后让旧条目「越界」 | 故意越界，是判据本身 |
| `19999` / `21000` / `18999` | 越界校验 | 故意越界，是判据本身 |
| `20099` | `test_pick_unknown_port_is_a_conflict` 的「没有这个条目」 | 只作为查询参数，pick 先查台账、不碰 socket；占住 20099 的整轮门禁照样绿 |

## 验证方法（可复跑）

```bash
# 1. 单跑
.venv/bin/python tests/run_all.py

# 2. 同一工作树里同时跑两套（同一个 shell，确保工作树相同）
( .venv/bin/python tests/run_all.py > /tmp/gate-a.log 2>&1; echo A=$? ) &
( .venv/bin/python tests/run_all.py > /tmp/gate-b.log 2>&1; echo B=$? ) &
wait; tail -2 /tmp/gate-a.log /tmp/gate-b.log

# 3. 先占住改之前用过的固定口，再跑整套
python - <<'PY' &
import socket, time
held = []
for p in (20021, 20095, 20099):
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", p)); s.listen(1); held.append(s); print("held", p)
time.sleep(180)
PY
.venv/bin/python tests/run_all.py

# 4. 占住动态段的第一个候选，证明「撞了就换下一个」
python -c 'import socket,time; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(("0.0.0.0",20101)); s.listen(1); time.sleep(180)' &
.venv/bin/python tests/run_all.py
```

第 3、4 步都要求整轮 `632/632 passed`；实测结果见上面「怎么发现的」那张表。第 4 步
之所以有效：本进程认领的段是 20100-20199（段首 20100 做守卫），分配从 20101 开始；
20101 被外部占住时，`free_port()` 必须走到 20102。

样式与对比度另跑（与 `run_all.py` 里的检查同一套）：

```bash
node tools/ui-audit.mjs        # 52 pass / 0 warn / 0 fail · 14 项检查域
node tools/contrast-check.mjs  # 42/42 过 4.5:1
```

## 变异验证（每条都真红过，改完已还原）

| # | 变异 | 触发方式 | 结果 |
|---|---|---|---|
| 1 | `free_port()` 撞了不换下一个候选，直接抛 | 外部占住 20101，跑 `TestPickAsksWhoAnswers` | exit 1：`PortUnavailable: 找不到空闲端口（范围 20101-20199，试过 1 个：[20101]；最后一次错误：[Errno 98] Address already in use）` |
| 2 | 候选段只给一段一个口（`_BAND_RANGES=((20100,20101),)`） | 两个进程先后抢同一段，第一个活着时第二个认领 | 第二个 exit 1：`PortUnavailable … 试过 1 个：[20100]` |
| 3 | 断言改回写死数字（`assertIn("20021", msg)`） | 跑 `TestPickAsksWhoAnswers` | exit 1：`AssertionError: '20021' not found in '端口 20107 …'` |
| 4 | 「故意越界」那条被改成随机段内口（`{"JP": 19999}` → `porthelp.free_port()`） | 跑 `TestCountryZones.test_bindings_validation` | exit 1：`AssertionError: PoolError not raised` |
| 5 | 去掉 `run_all.py` 导入期的状态写盘锁 | 同一工作树同时跑两套门禁 | 一套 exit 1：`FileNotFoundError: runtime/local.json.tmp -> runtime/local.json` |

第 5 条不是端口问题的变体，而是用来钉住「第二处共享写」确实必须处理：去掉锁之后
并发两跑又回到红。

## 边界

只改了 `tests/**` 与 docs/README：`mihomo_mgr.py` / `server.py` / `index.html` 一个
字节没动；没有改动端口条目分配、`host_port_busy`、`listener_answer` 这些被测行为，
也没有删用例、改判据或加 skip。新代码的第一条命令仍是完整的
`.venv/bin/python tests/run_all.py`，用例数与 rebase 后的 master 相同（632）。
