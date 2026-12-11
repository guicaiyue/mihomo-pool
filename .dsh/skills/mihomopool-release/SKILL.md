---
name: mihomopool-release
description: mihomo-pool 的发布轮：在已验过的 master 提交上打 tag 推 origin，核 tag 与产物清单。没有 CI、不自动上线。
---

# mihomo-pool：发布

通用流程见 skill `pipeline-release`。**这里只写差异。**

## 本项目的值

- 发布通道：没有 CI、没有镜像、没有自动上线。发布 = 在**已过门禁的 `master` 提交**上打注释 tag，推 `origin`（`guicaiyue/mihomo-pool`），再发 GitHub release 附源码包与产物清单。**不碰 `upstream`，不推 `master` 的代码改动。**
- 默认分支是 `master`，不是 `main`；`origin/master` 才是发布基线。
- 版本：仓库没有 `VERSION` 文件，面板自身版本就是 `server.py` 的 `panel_version()` 取的 git 短 sha + 提交日期。tag 只是给人的发行标记，用 `vYYYY.MM.DD`（同一天第二版 `vYYYY.MM.DD-2`），打在已验证的 sha 上，不为了发版改版本文件。
- 产物核验：`git ls-remote --tags origin` 能看到该 tag 且 sha 与本地一致；release 的 target 是同一个 sha；源码包能下载且解压后 `deploy.sh`、`start.sh`、`stop.sh` 都在。**只看「推上去了」不算，tag 必须指向验过的那个提交。**
- 部署：使用者自己 `./deploy.sh`（会建 venv、下 mihomo/sing-box 二进制、起服务）。本仓库不部署、不碰 NAS，也不发上线事件。
- 不动代码：这一轮只打 tag、写 release 说明；要改代码先退回开发。README 的测试数字过期不影响发版，但改动部署步骤要写进 release 说明。
