---
name: mihomopool-release
description: mihomo-pool 的发布轮：在已过门禁的 master 提交上打 v* tag 推 origin——打 tag 就是上线开关（Actions 构建推送镜像、发 mihomopool.deploy，NAS 拉镜像 up -d），等链路走完核线上 MPOOL_TAG/镜像 tag 就是这个 tag 的 sha，再发 GitHub release。合并 master 不上线。中台把「mihomo-pool：发布」派过来时使用。不触发：开发、检查、合并（各按对应规则与 skill）。
---

# mihomo-pool：发布

通用流程见 skill `pipeline-release`。**这里只写差异。**

## 本项目的值

- **打 `v*` tag 就是上线开关**：推 tag 后 GitHub Actions 构建推送镜像 `xirizhi/mihomo-pool:<完整 40 位提交号>`、发 `mihomopool.deploy` 事件，NAS（xrznas）上 `/vol1/1000/docker/ops/xrznas/mihomopool/deploy/run.sh` 拉镜像、`up -d`、验收，回执「上线了」；失败回「没上线：」，并把 `MPOOL_TAG` 写回上一版。合并 `master` 不触发这些（只跑门禁 + 镜像 build/冒烟），所以**发布轮是唯一动生产的一环：打完 tag 要等这条链路走完再核，别在链路没走完时说「发完了」。**
- 发布通道：在**已过门禁的 `master` 提交**上打注释 tag，推 `origin`（`guicaiyue/mihomo-pool`），再发 GitHub release 附源码包，写清这一版包含什么。**不碰 `upstream`，不推 `master` 的代码改动。** `workflow_dispatch` 勾 publish 是重试同一条链路的口子，正常发布走 tag。
- 默认分支是 `master`，不是 `main`；`origin/master` 才是发布基线。
- 版本：仓库没有 `VERSION` 文件，面板自身版本取自 `server.py` 的 `panel_version()`（来源有 image / git / mtime 三种，见 README；镜像自报 `MPOOL_BUILD_COMMIT` 前 12 位）。tag 既命名这一版、也触发上线，用 `vYYYY.MM.DD`（同一天第二版 `vYYYY.MM.DD-2`），打在已验证的 sha 上，不为了发版改版本文件。
- 产物核验，两条都要过：
  - **线上正在跑的 `MPOOL_TAG` / 镜像 tag 就是这个 tag 指向的完整 40 位提交号**（`detail.sha` 就是它；面板与回执里只显示前 12 位，别拿 12 位去比）。只读核对：`curl -s -H "Authorization: Bearer $MPOOL_TOKEN" http://<nas>:8006/api/v1/status` 里的 `panel_version`——`source=image` 且 `commit` 等于该 sha 的**前 12 位**才算数（`Dockerfile` 把 CI 的 `GIT_SHA` 写成容器环境 `MPOOL_BUILD_COMMIT`，镜像会自报构建版本）；`source=mtime` / `commit` 为空说明这个镜像没接上那条构建参数，那就退回看 NAS 上容器镜像 tag / compose 的 `.env` 里 `MPOOL_TAG` 并按「问不出自己是谁」上报。**对不上 = 上线没跑通（或还没跑完）：上报/交回，别自己 SSH 去 NAS 部署。**
  - `git ls-remote --tags origin` 能看到该 tag 且 sha 与本地一致；release 的 target 是同一个 sha；源码包能下载且解压后 `deploy.sh`、`start.sh`、`stop.sh` 都在。**只看「推上去了」不算，tag 必须指向验过的那个提交，而且线上跑的就是它。**
- 不动代码：这一轮只打 tag、写 release 说明；要改代码先退回开发。README 的测试数字过期不影响发版，但改动部署步骤要写进 release 说明（这一版包含什么，读 release 的人只能从这里知道）。

## 发布前隔离前置（与最后几个 PR 开发并行）

在打 tag 前，把隔离 18077 切到候选提交并验收，作为发布前置：

- `git -C <repo> archive <sha> | tar -x -C iso/code`，写入 `iso/code/.iso-build-commit=<完整 sha>`，保留 `bin/`、`geo/`、`.env`、`ports.conf`；
- 跑 `./iso-reset.sh` 要求 `RC=0`；核对 `panel_version.commit` 等于候选提交，检查节点数/延迟/geo、端口条目与 probe 基线；
- 207/209 夹具用本地确定性代理节点：`iso/fixtures_server.py` 监听 `127.0.0.1:21010–21036`；`sub-29` 保持 29 节点→23 合并/6 重复；`cron-diff` 保持 v1/v2 语义不变；**不依赖真实机场上游**；
- **排期**：隔离切版与夹具准备必须与最后几个 PR 的开发/检查**并行**推进（不占 8006/生产）；合并后发布前只补最终核对；发布轮只做 tag/上线/只读核对，不负责临时改隔离环境；发布后再补做隔离前置视为缺陷。

## 上线后只读 postcheck（必做，与隔离 18077 前置并列）

打 tag、链路走完（镜像已 `up -d` 且线上 `panel_version` 指向本 tag 的完整 sha）之后、交接产品体验之前，必须在仓库根对线上做一次只读 postcheck：`tools/prod_postcheck.py`（零依赖 stdlib、只发 GET、不写生产、不触发刷新/测速/reload、不自动修复）。token 只从环境变量 `MPOOL_TOKEN` 读，**不打印、不落盘、不放进 URL**；base URL 用 `--base-url` 或 `MPOOL_BASE_URL`，期望提交用 `--expect-commit` 或 `MPOOL_EXPECT_COMMIT`（40 位或前 12 位）：

```bash
cd <仓库根> && set -a && . ./.env && set +a \
  && python3 tools/prod_postcheck.py \
       --base-url http://192.168.1.4:8006 \
       --expect-commit <完整 40 位提交号> \
       --baseline tools/prod_postcheck_baseline.json
```

- 输出逐项 `PASS/FAIL <id> <证据摘要>` 与最后汇总 `N passed, M failed`；**任何 FAIL 或退出码非 0（1=检查失败，2=参数/配置错误）都按上线未通过/未完成处理**，不要为了绿放宽检查或改生产。把完整输出（含退出码）保存到发布回执/item；token 不得出现在输出或回执里。
- 它与隔离前置、`tools/listeners-watch.py`、面板/`/health`/`/api/v1/status` 检查**缺一不可**：`prod_postcheck.py` 核版本/计数/慢超时节点出口 IP 与地理/两种账本/listeners/端口条目基线；`tools/listeners-watch.py` 现问现答逐口核「现在是谁在应答」；面板与 `/health`/`status` 供人与容器健康探针看。postcheck 通过不代表可以跳过 `listeners-watch.py`，反之亦然。
- 脚本接口参数化（`--profile-json`/`--field-map` 可覆盖端点与字段路径），只用于只读核对；不改各项目旧接口契约。

## worker 失败重试/接管

- autoloop 遇 `proxy_unavailable` 等临时失败会自动退避重试，并保留主检出未提交改动；不要马上另派一轮或重复派工。
- 接管前先用 `rules.mjs runs` + `agent-autoloop why <轮次>` + `git status`/`git branch` 查原轮状态与保留改动，确认哪些活已做过、哪些改动还在。
- **接管判据**：须核实原会话已终止、无在途任务；按 `item-owner.py release/reclaim` 记录接管证据（原 RUN、终态、分支、保留提交/改动、新 RUN），再继续剩余步骤；未确认不得抢占。
