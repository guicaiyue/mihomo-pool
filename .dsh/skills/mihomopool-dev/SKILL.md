---
name: mihomopool-dev
description: mihomo-pool 的开发轮：分析 → 开发自测 → 交棒给检查。中台把「mihomo-pool：开发」派过来时使用。
---

# mihomo-pool：开发

通用流程见 skill `pipeline-dev`（母本在 ~/work/dotfiles/ai/pipeline/pipeline-dev）。**这里只写本项目与母本不一样的地方。**

## 本项目的值

- 门禁：见 `pipeline.conf` 的 `gate`（三条一起跑，现跑；用例数与检查项数以当轮输出为准，不记数字）。
- 分支与推送：默认分支是 `master`；从 `master` 切工作分支，只推 `origin`（`guicaiyue/mihomo-pool` 这个 fork），**不碰 `upstream`，不推 `master`**。

## 仓库红线（改了会出错）

- `runtime/config.yaml` 是生成的，禁止手改；`configs/source.yaml` 是合并产物，改来源走面板或 `configs/sources/` 下的单文件。
- 面板样式禁令：圆角只用 8/10/14/999，字号只用 11/12/13/14/16/20/22/26/30，卡片零阴影；禁彩色主色、渐变、emoji、页面自己写颜色（组件只写 `var(--*)`）。
- 改样式前先读 README「面板样式」一节；交付前必须跑 `node tools/ui-audit.mjs` 与 `node tools/contrast-check.mjs`，FAIL 一条都不行。
- `runtime/`、`configs/`、`bin/`、`.env`、`.local/` 不进提交（`.gitignore` 已挡，别用 `git add -f` 绕过）。
- 门禁里三个文件三件事：`tests/` 是行为回归，`static/app.css` 是唯一颜色来源，`server.py` 的 `panel_version()` 从 git 短 sha 取面板版本。

## 交棒

- 回执第一行写「mihomo-pool 这次改 <什么>，检查见下」。
- 回执末尾附 `agent-autoloop` 块，在 `events` 里发 `type: mihomopool.check`：`id` 每轮不同、含轮次号；`subject` 写事项/对象；`summary` ≤200 字；`detail` 带分支与 sha。不要只发 `notice`，也不要自己调用 `agent-autoloop emit`。
- 这一轮不 tag、不发布、不改 README 里的部署命令（属于发布轮）。
