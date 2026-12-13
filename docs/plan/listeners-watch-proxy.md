# item 110：门禁与上线核对脚本被环境里的 http_proxy 骗

> 分支 `fix/listeners-watch-proxy`（从 `origin/master` f63a271 切出）。只改
> `tests/test_listeners_watch.py` 与 `tools/listeners-watch.py`，另加本文。
> 生产代码、`tests/run_all.py`、`tests/portpool.py`、`deploy/` 一律没动。

## 现象

这台机器上 `http_proxy` 是常用变量（`git fetch` 也要走 `127.0.0.1:7897`）。开发者在
导出了代理的 shell 里跑门禁，会多一条跟改动无关的红：

```
FAIL: test_connection_refused_exits_three (...)
AssertionError: '连不上' not found in
  '[2026-12-13 14:19:49] 问不到：/api/v1/listeners?budget=5 回 HTTP 502\n'

Ran 657 tests in 44.831s
FAILED (failures=1)
mihomo-pool tests: 656/657 passed
```

同一份 checkout 去掉代理变量：`657/657 passed`。

## 机制

1. `tests/test_listeners_watch.py::run_tool()` 用 `subprocess.run([...])` 起
   `tools/listeners-watch.py`，**不传 env，继承父进程**；工具侧 `urllib.request.urlopen()`
   的默认 opener 会读 `http_proxy`/`https_proxy`/`all_proxy`。于是「连一个刚关掉的口」
   被本地代理接走、回 HTTP 502，`连不上` 这条真实契约被环境改写。
2. 工具拿到 `回 HTTP 502` 时不说这可能是代理：真用户带代理核线上
   （`--base-url http://192.168.1.4:8006`）分不清「代理接走了」还是「面板真挂了」。
   退出码本来是对的（3 = 问不到），缺的是一句人话。

## 方案

- **门禁不读环境代理**：`run_tool()` 起子进程时传一份删掉 `http_proxy`/`https_proxy`/
  `all_proxy`/`no_proxy`（大小写都算）的环境。选「删掉」而不是「设
  `no_proxy=127.0.0.1,localhost`」：删掉后子进程里根本没有代理配置，输出与开发者
  shell 完全无关；`no_proxy` 只覆盖它列出的地址，漏一个（例如用例里指向本机的
  `0.0.0.0` 或容器网段）就重新会被骗。`run_tool(..., extra_env=...)` 给「要故意带代理」
  的那条用例用，默认一律干净。
- **工具说清「可能是代理」**：`_get()` 在请求失败（连不上/超时）或非 2xx 时，若环境里
  有代理变量，就在 `WatchError` 里补一句：点名是哪个变量、指向哪、本地/内网地址用
  `no_proxy` 怎么绕。**退出码语义一个都不改**；没有代理变量时这句话不出现，正常路径
  输出逐字不变。

## todo

- [x] 写用例：父进程带代理时子进程仍直连、结果与不带代理完全一致（变异：去掉 env 清洗必红）
- [x] 写用例：假代理桩（记请求、回 502）+ 关着的口 → 输出同时有「哪个变量」与 `no_proxy`，退出码 3
- [x] 写用例：没有代理时同一场景输出与改动前逐字一致
- [x] 实现 `run_tool()` 的 env 清洗
- [x] 实现工具的代理提示
- [x] 变异反证两处（去掉 env 清洗、去掉工具提示），各自在变异体上红
- [x] 两种环境（导出代理 / 不导出）各跑整套门禁，全绿 0 skipped
- [x] `ui-audit` / `contrast-check` 全绿

## 基线

- 改动前，无代理：`Ran 657 tests` → `mihomo-pool tests: 657/657 passed`。
- 改动前，`http_proxy=https_proxy=ALL_PROXY=http://127.0.0.1:7897`：
  `FAILED (failures=1)` → `656/657 passed`，红的就是
  `test_connection_refused_exits_three`（输出里 `回 HTTP 502`）。
- 无代理、关着的口，工具当前输出（逐字）：

  ```
  [2026-12-13 14:20:20] 问不到：连不上 http://127.0.0.1:51149/api/v1/listeners?budget=5：[Errno 111] Connection refused
  ```

## 结果

### 新增用例（`TestGateDoesNotReadAmbientProxy`，4 条）

1. `test_same_result_with_and_without_proxy_in_parent`：假代理桩记请求，父进程环境里
   临时放 `http_proxy`/`https_proxy`/`ALL_PROXY` 指向它；带与不带代理两跑 stdout
   必须一字不差，且代理桩一个请求都没收到。
2. `test_tool_says_proxy_may_be_the_one_answering`：用假代理桩当 `http_proxy`（小写、
   大写各跑一次），`--base-url` 指向刚关掉的口；输出必须点名变量、指向哪、给出
   `no_proxy` 绕法，退出码仍是 3，且代理桩确实收到了那条目标地址的请求。
3. `test_output_without_proxy_is_verbatim_unchanged`：没有代理变量时，输出钉成改动前
   的逐字文本（只把时间戳换成 `[TS]`）。
4. `test_a_plain_502_without_proxy_env_says_nothing_about_proxies`：真面板回 502 但
   环境里没有代理变量时，一个字都不许提代理。

### 假代理桩那条用例的输出（实测）

```
exit = 3
问不到：/api/v1/listeners?budget=5 回 HTTP 502：{"ok": false, "error": "proxy says bad gateway"}（这可能是代理：环境里的 http_proxy=http://127.0.0.1:45721 会被 urllib 当成出口，连本地/内网地址也可能先发给它，它回的 502 / 登录页看起来就是目标在报错。要直连就给目标设 no_proxy，例如 no_proxy=127.0.0.1,localhost,192.168.0.0/16；或者临时 unset 掉这些变量再跑）
代理桩收到 = ['http://127.0.0.1:52825/api/v1/listeners?budget=5']
```

### 变异反证

- 去掉 `run_tool()` 的 env 清洗（回到父提交的「继承父进程环境」）：
  `test_same_result_with_and_without_proxy_in_parent` 红，`exit 3 != 0`，输出为
  `问不到：/api/v1/listeners?budget=5 回 HTTP 502`（代理桩接走了请求）。
- 让 `proxy_note()` 恒返回空串（去掉工具那句提示）：
  `test_tool_says_proxy_may_be_the_one_answering` 的小写/大写两跑都红
  （`'http_proxy' not found ...`）。
- 把新用例放到父提交 `origin/master` 的 `tools/listeners-watch.py` 上（工具还没有
  `proxy_note`）并让 `run_tool()` 恢复继承环境：`Ran 4 tests ... FAILED (failures=3)`
  （第 1 条 + 第 2 条的两个子测试红；逐字不变与「无代理不提代理」两条在父提交上本来
  就绿，符合预期）。

### 门禁（两种环境各跑一轮，同一 checkout）

| 环境 | tests/run_all.py | ui-audit | contrast-check |
|---|---|---|---|
| 不导出代理 | `Ran 661 tests` · `661/661 passed` · 0 skipped | `52 pass / 0 warn / 0 fail` · 14 项检查域 · OK | `42/42 过 4.5:1` |
| `http_proxy=https_proxy=ALL_PROXY=http://127.0.0.1:7897` | `Ran 661 tests` · `661/661 passed` · 0 skipped | `52 pass / 0 warn / 0 fail` · 14 项检查域 · OK | `42/42 过 4.5:1` |

两轮完全一致。新增端口全部 `bind(("127.0.0.1", 0))` 由系统分配，没有写死端口；
`tests/run_all.py`、`tests/portpool.py`、生产代码与部署件都没动。
