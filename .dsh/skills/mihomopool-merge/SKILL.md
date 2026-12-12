---
name: mihomopool-merge
description: 把 mihomo-pool 检查通过的分支合回 master：解冲突、在 master 上重跑门禁、推 origin，合完不发任何后续事件。中台把「mihomo-pool：合并」派过来时使用。不触发：发布（那是 mihomopool.publish）、该不该合（那是检查轮）。
---

# mihomo-pool：合并

**你的活只有一个：把检查通过的那个分支合进 `master`，并保证门禁在 `master` 上是绿的。** 合完就结束，不发事件——发版归发布轮。但记住：**推 `master` 本身就是上线**——GitHub Actions 会构建镜像并发 `mihomopool.deploy`，NAS 上自动拉镜像 `up -d`、验收。所以这次合并直接进生产。

## 输入

事件 detail 里有 `branch`（分支名）和 `sha`（分支尖端）。缺任何一个就 `fail "事件里没有 branch/sha"`，不要猜。

## 本项目的值

- 默认分支是 **`master`**，不是 `main`。远端只有两个：`origin`（`guicaiyue/mihomo-pool`，我们的 fork，可以推）和 `upstream`（`qq928820655/mihomo-pool`，**只读，永远不推**）。
- 门禁三条，缺一条不算绿：
  `.venv/bin/python tests/run_all.py && node tools/ui-audit.mjs && node tools/contrast-check.mjs`
  基线是命令输出（x/x passed、0 FAIL、全部 ≥4.5:1），不写死数字。
- 这一轮**不动**运行时：不 `./start.sh`、不 `./stop.sh`、不改 `runtime/`、不动生产 pool 的端口与配置。合并只做 git + 门禁。**但推到 `master` 会触发自动上线**：本机什么都不用动，NAS 上会自己换成这次的镜像——所以门禁真绿、内容真验过才推。

## 步骤

```bash
cd /home/xirizhi/Projects/mihomo-pool
git fetch origin
git checkout master && git pull --ff-only origin master
git merge --no-ff origin/<branch> -m "merge: <branch>（检查通过）"
.venv/bin/python tests/run_all.py && node tools/ui-audit.mjs && node tools/contrast-check.mjs
git push origin master
```

- 门禁红了 → **不要推**。`git reset --hard origin/master` 回到远端状态，发 `mihomopool.develop` 退回开发，detail 写清哪条门禁红、红了什么。
- 推完就结束。不盯着 Actions 跑完（推送后会自动构建并上线，成败看 NAS 回执——那属于上线，不是合并卡住），不发 `mihomopool.publish`。
- 顺手把检查那张卡 `resolve` 掉。

## 冲突红线

- 不许 `git checkout --ours/--theirs` 糊弄；解完必须重跑门禁，红了按上面的退回路径走。
- 冲突落在这些文件上，**先 `ask` 主人，别自己定**：`pipeline.conf`、`.env.example`、`deploy.sh`、`docker-compose*`、`configs/ports.conf`，以及 `runtime/config.yaml`、`runtime/port_entries.json` 的生成逻辑（`mihomo_mgr.py` 里负责注入与端口条目的那几段）。
- `upstream` 的任何东西都不合并进来，也不推进去。
