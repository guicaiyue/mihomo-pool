---
name: mihomopool-release
description: mihomo-pool 的发布轮：在已验过、已上线的 master 提交上打 tag 推 origin、发 GitHub release，并核 tag 指向的 sha 就是线上正在跑的 MPOOL_TAG。上线在合并 master 时已自动完成，这一轮不触发部署。
---

# mihomo-pool：发布

通用流程见 skill `pipeline-release`。**这里只写差异。**

## 本项目的值

- 上线已经发生过了：合并 `master` 时 GitHub Actions 就构建推镜像 `xirizhi/mihomo-pool:<sha12>`、发 `mihomopool.deploy` 事件，NAS（xrznas）上 `/vol1/1000/docker/mihomopool/deploy/run.sh` 拉镜像、`up -d`、验收，回执「上线了」（失败回「没上线：」，并把 `MPOOL_TAG` 写回上一版）。这一轮**只做 tag + GitHub release**：不重新部署、不发上线事件、不自己 SSH 上 NAS。
- 打 `v*` tag 不再是上线开关：它只剩「给这一版命个名 + 建 GitHub release」的意思。上线由合并 `master` 触发，跟 tag 无关。
- 发布通道：在**已过门禁、已上线的 `master` 提交**上打注释 tag，推 `origin`（`guicaiyue/mihomo-pool`），再发 GitHub release 附源码包，写清这一版包含什么。**不碰 `upstream`，不推 `master` 的代码改动。**
- 默认分支是 `master`，不是 `main`；`origin/master` 才是发布基线。
- 版本：仓库没有 `VERSION` 文件，面板自身版本就是 `server.py` 的 `panel_version()` 取的 git 短 sha + 提交日期。tag 只是给人的发行标记，用 `vYYYY.MM.DD`（同一天第二版 `vYYYY.MM.DD-2`），打在已验证的 sha 上，不为了发版改版本文件。
- 产物核验，两条都要过：
  - **tag 指向的 sha 就是线上正在跑的 `MPOOL_TAG`**。看线上这一版的办法（只读）：`curl -s -H "X-Token: $MPOOL_TOKEN" http://<nas>:8006/api/v1/status` 里的 `panel_version`，或 NAS 上容器镜像 tag / compose 的 `.env` 里 `MPOOL_TAG`（镜像里没有 `.git` 时 `panel_version` 可能只报 mtime、commit 为空，那就以镜像 tag / `MPOOL_TAG` 为准）。**两个 sha 不一致 = 自动上线没跑通：交回/上报，别自己 SSH 去 NAS 部署。**
  - `git ls-remote --tags origin` 能看到该 tag 且 sha 与本地一致；release 的 target 是同一个 sha；源码包能下载且解压后 `deploy.sh`、`start.sh`、`stop.sh` 都在。**只看「推上去了」不算，tag 必须指向验过的那个提交。**
- 不动代码：这一轮只打 tag、写 release 说明；要改代码先退回开发。README 的测试数字过期不影响发版，但改动部署步骤要写进 release 说明（这一版包含什么，读 release 的人只能从这里知道）。
