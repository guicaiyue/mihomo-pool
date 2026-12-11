# 流水线的合并环（2026-12-11 补）

## 原来缺什么

三条规则的链条是 `mihomopool.develop → .check → .publish`：

- 开发轮：从 `master` 切分支，**只推 origin，不推 master**；
- 检查轮：通过就发 `mihomopool.publish`（detail 带分支名与 sha）；
- 发布轮：「在已过门禁的 `master` 提交上打 tag」。

**没有任何一步把分支合进 `master`。** 于是发布轮会在旧提交上打 tag，
而整轮看起来是绿的——比「没合并」更糟：它给出一个像是发过版的结论。

## 现在怎么闭合

| 环节 | 谁做 | 事件 |
|---|---|---|
| 开发 | `dsh`，在仓库检出里 | 收 `mihomopool.develop`，发 `mihomopool.check` |
| 检查 | `dsh` | 通过发 `mihomopool.merge`，不过发回 `.develop` |
| 合并 | `dsh-limit`，独立 `group: mihomopool-merge` | 合进 `master` 并在 master 上重跑门禁，推 `origin`；失败发回 `.develop` |
| 发布 | `dsh-full` | 在已验过的 `master` 提交上打 `vYYYY.MM.DD` tag 推 `origin`，核 tag 与产物 |

合并轮只做 git + 门禁，不起服务、不占端口，所以不跟开发/检查同组排队
（小故事铺 2026-12-01 的教训：共组时 6 轮排队、每轮等 1.5–2.5 小时）。

## 合并轮的规矩（项目层 skill `mihomopool-merge`）

- 默认分支是 `master`，不是 `main`；`origin` 可推，`upstream` 只读。
- 合完在 `master` 上**重跑**门禁三条：分支上绿不代表合起来绿。
- 不许 `--ours/--theirs` 糊弄冲突；解完门禁红了就退回 `.develop` 并写清卡在哪。
- 冲突落在 `pipeline.conf`、`.env.example`、`deploy.sh`、`configs/ports.conf` 或生成逻辑上，先 `ask` 主人。
- 这一轮不发 `publish`：推完就结束，打 tag 归发布轮。

## 另一条教训：要人做事的卡必须留回来的路

`中台：接入新项目` 09:16 发的卡「mihomo-pool 的流水线等你合并」，两条 PR 10:10 就合了，
卡却一直开到 19:20 才被手动结掉——中间九个小时没有任何东西会去看它。

系统外的事（等人合并、等人装东西）**没有下一轮**，所以发卡那一轮必须留回来的路
（回执带 `later` 到点重跑），或者干脆不发卡、把「还差什么」写进回执正文。
