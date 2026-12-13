# item 118：镜像冒烟的响应体写在共享 /tmp 的固定名上 → 并发两套门禁互相截断

> 分支 `guicaiyue/smoke-tmp`（从 `origin/master` f42b6ed 切出）。只改
> `deploy/docker-smoke.sh`、`tests/test_docker.py`、`README.md` 与本文；生产代码、面板、
> `tests/portpool.py`、`tests/run_all.py`、`Dockerfile`、CI workflow 一律没动。
> 只推 origin，不碰 upstream，不推 master。

## 现象（本机实测）

`deploy/docker-smoke.sh` 把每个 HTTP 响应体写到**宿主机共享 /tmp 的固定名**上：

```
:60   code=$(curl -s -o /tmp/smoke-health.json -w '%{http_code}' ... "$BASE/health")
:69   health=$(cat /tmp/smoke-health.json)
:106  code=$(curl -s -o /tmp/smoke-import.json ...)   # 失败信息里 cat 它
:124  code=$(curl -s -o /tmp/smoke-entry.json  ...)
:154  code=$(curl -s -o /tmp/smoke-off.json    ...)
```

`tests/test_docker.py::TestSmokeDecidesLikeTheDeployCheck` 已经把**端口**（桩随机口 →
`SMOKE_PORT`）与**容器名**（`SMOKE_NAME=smoke-gate-<pid>`）按这次运行隔开了，唯独这四个
响应体全机共用一个名字：A 的 `curl -o` 会把 B 刚要 `cat` 的文件截断。

**实测（父提交 f42b6ed，同一个用例类，2 进程并发 × 24 轮）**：24 轮里红 4 轮
（round 5 的 B，round 14 / 18 / 19 的 A），四份失败信息同句，`/health` 的体是**空的**：

```
round 5:  A=0 B=1
round 14: A=1 B=0
round 18: A=1 B=0
round 19: A=1 B=0
red rounds: 4 / 24
```

```
FAIL: test_every_port_ours_and_a_disabled_one_not_counted
AssertionError: 1 != 0 :   容器起来了：…
  /health 200（等了 0s）
::error::docker 冒烟失败：/health 没回 ok：
healthy
--- 面板日志（尾 40 行）---

FAIL: test_an_image_that_cannot_say_which_build_it_is_fails
AssertionError: '而不是 image' not found in '::error::docker 冒烟失败：/health 没回 ok：\nhealthy\n--- 面板日志（尾 40 行）---\n'

FAIL: test_a_port_answered_by_someone_else_turns_it_red
AssertionError: '全都由本池在应答' not found in '::error::docker 冒烟失败：/health 没回 ok：\nhealthy\n--- 面板日志（尾 40 行）---\n'
```

**这不是判据坏了**：冒烟脚本第 2 步刚拿到 200，第 3 步 `cat` 到的却是别人刚截断的空文件，
于是红在错的一步——读起来像「这次改动把面板弄挂了」。它和 item 108 / item 103 是同一族，
只是位置在 `deploy/` 而不是 `tests/portpool.py`。

顺带：这四个文件**从来没人删**。父提交上任何一次整跑（门禁用例、CI 的 docker workflow、
手工冒烟）跑完都在 `/tmp` 留 4 个：

```
$ ls /tmp | grep smoke
smoke-entry.json  smoke-health.json  smoke-import.json  smoke-off.json
```

## 判据

**中间文件名的唯一性范围是「共享同一个 /tmp 的进程集合」，不是「同一个进程 / 同一个
用例」。** 这个仓库已经把这条用在端口（`tests/portpool.py`）、容器名（`SMOKE_NAME=smoke-gate-<pid>`）
与用例临时文件名（item 104/106）上；只剩这四处还是固定名。跑完不在共享临时区留东西
是同一件事的另一面。

全仓扫过（`*.sh` / `*.py` / `*.mjs`，不限扩展名也核过）宿主机侧 `/tmp` 的固定写，**只剩**
`deploy/docker-smoke.sh` 这四个。其余 `/tmp/...` 都不是这一族：

- `docker cp "$SUB" "$NAME:/tmp/sub.yaml"` 与 `-d '{"path":"/tmp/sub.yaml",…}'`：**容器里**的路径；
- `Dockerfile` 的 `/tmp/fetch-asset.sh` / `/tmp/mihomo.gz`：构建阶段；
- `tests/test_controller.py:115` 的 `/tmp/bad-config.yaml`：只是当参数递给 `load_config`，从不写它。

所以判据不是「grep 出没有 `/tmp`」，而是「**宿主机**侧的写目标（`curl -o` / 重定向 /
`cat` 的目标）不许是共享固定名」。

## 修法

1. 脚本开头建**这次运行自己的临时目录**，`trap` 里连删目录一起收尾：

```sh
TMPROOT=${SMOKE_TMP:-/tmp}
cleanup() {
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    if [ -n "${WORK:-}" ]; then rm -rf "$WORK"; fi
}
trap cleanup EXIT
if ! WORK=$(mktemp -d "$TMPROOT/smoke.XXXXXX" 2>/dev/null); then
    echo "::error::docker 冒烟失败：临时目录建不起来（模板 $TMPROOT/smoke.XXXXXX）：…" >&2
    exit 1
fi
say "临时目录：$WORK"
```

四个响应体改成 `$WORK/health.json` / `import.json` / `entry.json` / `off.json`，失败信息里
`cat` 的也是**自己那份**。`mktemp` 失败走的是自己那一句「临时目录建不起来」并立刻退出
（**可诊断的失败**，不会长成「/health 超时」），而且发生在起容器之前。

2. 三处固定次数改成可覆盖，**默认值一个都没调小**：

| 等什么 | 环境变量 | 默认 |
|---|---|---|
| 面板 `/health` 200 | `SMOKE_WAIT` | 60 |
| 端口条目的 listener 在听 | `SMOKE_WAIT_LISTENER` | 20 |
| 容器自检 healthy | `SMOKE_WAIT_HEALTHY` | 90 |

失败信息里的秒数跟着变量走（`"${WAIT}s 内面板没有 /health 200"`），不会出现「变量是 2、
话里写 60」。运行时核过：桩永远回 503、`SMOKE_WAIT=2` →

```
elapsed 1.0s rc=1
::error::docker 冒烟失败：2s 内面板没有 /health 200（最后 code=503）
```

（也就是说红用例要验后面的环时，不必陪跑 60 秒。）

## 新用例（`tests/test_docker.py`）

| 用例 | 形态 | 父提交上红的样子 |
|---|---|---|
| `TestDockerSmoke.test_response_bodies_go_into_this_runs_own_tmp_dir` | **静态**：按形态（`curl -o` / 重定向 / `cat` 的目标）断言宿主机侧不许有 `/tmp/…`；正面钉四个 `"$WORK/…"` | `Lists differ: [('/tmp/smoke-health.json', 'code=$(curl -…')] != []`（8 个目标） |
| `TestDockerSmoke.test_the_tmp_dir_is_per_run_and_removed_on_exit` | 静态：`WORK=$(mktemp -d "$TMPROOT/smoke.XXXXXX"`、`SMOKE_TMP`、`cleanup()` 里有 `rm -rf "$WORK"`、「临时目录建不起来」 | `'WORK=$(mktemp -d "$TMPROOT/smoke.XXXXXX"' not found in …` |
| `TestDockerSmoke.test_wait_limits_are_overridable_and_defaults_stay_put` | 静态：三个 `SMOKE_WAIT*:-默认` 存在且默认值等于 60/20/90，循环里真的拿变量比 | 三个变量都不存在 → 红 |
| `TestSmokeDecidesLikeTheDeployCheck.test_an_unusable_smoke_tmp_is_reported_as_a_tmp_problem` | **行为**：`SMOKE_TMP` 指到「模板父路径是个普通文件」（谁都不成立，root 也一样）与 `0o500` 目录（非 root 时），必须 exit 1 + 「临时目录建不起来」，且**不许**出现 `/health 没回 ok` 或「容器起来了」 | `0 != 1`：父提交无视 `SMOKE_TMP`，照常起容器、跑到 `/health` |
| `TestSmokeDecidesLikeTheDeployCheck.test_every_run_gets_its_own_tmp_dir_and_leaves_none_behind` | **行为**：同一 `SMOKE_TMP` 连跑两次，两个临时目录**不同**、都在 `SMOKE_TMP` 下、跑完都不在了、临时区为空 | `unexpectedly None`：父提交没有「临时目录：…」这句，两次运行共用一个 `/tmp` 固定名 |

`_run()` 现在默认把 `SMOKE_TMP` 设到用例自己的临时目录：这一条本身就是「不碰共享区」，
顺带让同一轮门禁里的用例彼此也不共享任何临时名。

静态那条按**形态**查，不误伤容器内的 `/tmp/sub.yaml`：`docker cp` 与
`{"path":"/tmp/sub.yaml"}` 都不是 `curl -o` / 重定向 / `cat` 的目标。

### 为什么没有写「两套真并发」那条用例

试过了，**做不到稳定红**，所以按任务书改成上面两条确定性的：

- 撞车窗口是「A 的 `curl -o` 关掉文件」到「A 的 `cat` 打开文件」之间那几微秒；父提交上
  实测 24 轮 4 红（约 17%，和任务书里的 8 轮 2 红同量级），并**不稳定**。
- 一条断言「绿那套必须仍然绿」的用例在父提交上约 17% 概率红，在**回归后**的代码上约 83%
  概率绿——两个方向都不可靠：既会给人假红（被当成环境抖动重跑掉），又挡不住回归。
  本仓库对这种情况的处理是一致的（见 `test-port-isolation.md` 的「还剩哪些只能靠重跑」）：
  能确定性造出来的才写进用例。
- 换成确定性断言后，「唯一性范围是共享 /tmp 的进程集合」这条判据反而更硬：静态断言挡
  固定名回潮，行为断言挡「两次运行共用一个名字」与「跑完不删」。

## 复现命令

```bash
cd <工作树>          # 父提交 f42b6ed 或修后都行
T=$(mktemp -d)
run() { ./.venv/bin/python -B -m unittest tests.test_docker.TestSmokeDecidesLikeTheDeployCheck >"$1" 2>&1; echo $? >"$1.rc"; }
for r in $(seq 1 8); do
  run "$T/A$r.log" & run "$T/B$r.log" & wait
  echo "round $r: A=$(cat $T/A$r.log.rc) B=$(cat $T/B$r.log.rc)"
done
grep -l "没回 ok" "$T"/A*.log "$T"/B*.log   # 红的那几份里是空体
ls /tmp | grep smoke                        # 父提交：四个固定名
```

判断红绿用进程退出码（`$1.rc`）或 `subprocess.run(...).returncode`，**不要**接
`| tail`——拿到的是 tail 的退出码。

## 变异记录（就地改源码，`python -B`，没有 `__pycache__` 残留）

### a. `$WORK/health.json` 改回 `/tmp/smoke-health.json`

```
$ sed -i 's#"\$WORK/health.json"#/tmp/smoke-health.json#g' deploy/docker-smoke.sh
$ ./.venv/bin/python -B -m unittest \
    tests.test_docker.TestDockerSmoke.test_response_bodies_go_into_this_runs_own_tmp_dir \
    tests.test_docker.TestSmokeDecidesLikeTheDeployCheck.test_every_run_gets_its_own_tmp_dir_and_leaves_none_behind
FAIL: test_response_bodies_go_into_this_runs_own_tmp_dir
AssertionError: Lists differ: [('/tmp/smoke-health.json', 'code=$(curl -…')] != []
Ran 2 tests in 1.308s
FAILED (failures=1)
```

恢复后 `sh -n` 通过、两条用例绿。

### b. 去掉 `trap` 里的 `rm -rf "$WORK"`

```
$ # cleanup() 里删掉 `if [ -n "${WORK:-}" ]; then rm -rf "$WORK"; fi`
$ ./.venv/bin/python -B -m unittest \
    tests.test_docker.TestDockerSmoke.test_the_tmp_dir_is_per_run_and_removed_on_exit \
    tests.test_docker.TestSmokeDecidesLikeTheDeployCheck.test_every_run_gets_its_own_tmp_dir_and_leaves_none_behind
FAIL: test_the_tmp_dir_is_per_run_and_removed_on_exit
AssertionError: 'rm -rf "$WORK"' not found in 'cleanup() {\n    docker rm -f "$NAME" >/dev/null 2>&1 || true\n}\n'
FAIL: test_every_run_gets_its_own_tmp_dir_and_leaves_none_behind
AssertionError: True is not false : 跑完要把自己的临时目录删掉：/tmp/tmptuxzrbu4/tmp/smoke.foRs13
Ran 2 tests in 0.689s
FAILED (failures=2)
```

恢复后两条绿。

## 验收（本工作树实测）

- **父提交红**：上面「现象」那一节，2 进程 × 24 轮 4 红，全是 `/health 没回 ok：` 空体。
- **修后同条件 8 轮 0 红**：16 次整跑全 `OK`，`A=0 B=0` 八轮。
- **`/tmp` 跑前跑后快照**：`ls -a /tmp | sort` 两次 diff **无差异**，`/tmp` 下既没有
  `smoke-health.json|smoke-import.json|smoke-entry.json|smoke-off.json`，也没有残留的
  `smoke.XXXXXX` 目录。
- **门禁**（`env -u http_proxy -u https_proxy -u all_proxy .venv/bin/python tests/run_all.py`）
  与 `node tools/ui-audit.mjs`、`node tools/contrast-check.mjs`：见 PR 描述与回执（0 skipped）。

## 改了哪些文件

- `deploy/docker-smoke.sh`：`WORK=$(mktemp -d "$TMPROOT/smoke.XXXXXX")` + `trap` 里删目录 +
  `mktemp` 失败自己说清并退出；四个响应体进 `$WORK/`；三处等待上限可覆盖（默认不变）；
  用法注释补上 `SMOKE_TMP` 与三个 `SMOKE_WAIT*`。
- `tests/test_docker.py`：`_run()` 支持 `env_extra` 且默认把 `SMOKE_TMP` 指到用例自己的
  临时目录；新增 5 条用例（3 条静态 + 2 条行为）。
- `docs/plan/smoke-tmp-isolation.md`：本文。
- `README.md`：「门禁」段补上「中间文件也不许共享固定名」。

## 不保证 / 留给后续

- **没有把并发撞车本身写成用例**（理由见上）：残余是「有人把固定名改回去」时，静态那条会红，
  但「真并发互相截断」这个现象只有跑多轮才看得到，属于只能靠重跑的那一族。
- `SMOKE_WAIT_*` 只调短、不调长：本机 / CI 的镜像冒烟仍然按 60/20/90 秒等，**没有**为了跑得
  快把默认值压小。
- 不动 `tests/portpool.py`、`tests/run_all.py`（item 119 同族另一处）、`server.py` 的导入/
  刷新转换、`mihomo_mgr.check_ip_quality`、`Dockerfile`、`deploy/docker-entrypoint.sh`、
  CI workflow 的语义。
- `Dockerfile` 构建期的 `/tmp/fetch-asset.sh`、`/tmp/mihomo.gz` 与 `docker cp` 的容器内
  `/tmp/sub.yaml` 不是这一族，未动。
