---
name: mihomopool-dev
description: mihomo-pool 的开发轮：分析 → 开发自测 → 交棒给检查。中台把「mihomo-pool：开发」派过来时使用。不触发：检查、合并、发布（各按对应规则与 skill）。
---

# mihomo-pool：开发

通用流程见 skill `pipeline-dev`。**这里只写本项目与母本不一样的地方。**

## 本项目的值

- 门禁：见 `pipeline.conf` 的 `gate`（三条一起跑，现跑；用例数与检查项数以当轮输出为准，不记数字）。
- 分支与推送：默认分支是 `master`；从 `master` 切工作分支，只推 `origin`（`guicaiyue/mihomo-pool` 这个 fork），**不碰 `upstream`，不推 `master`**。

## 开工前：影响面清单 + 负例测试（必须）

写代码/改文案之前，先在 plan（`docs/plan/<事项>.md`）和交棒回执里逐项列出影响面，缺一项不得交棒：

- **受影响的接口 / 字段 / 聚合数 / 文案与刷新路径**：哪个路由、返回字段、聚合计数、界面文案、手动/自动/定时刷新路径会变；
- **状态文件与落盘 / 迁移**：涉及 `runtime/`、`configs/`、`configs/sources/` 的哪个文件，写盘时机、失败回滚、旧格式/缺字段如何兼容迁移；
- **计数 / 不变量**：改完必须保持什么等式（例如视图合计 = 运行时节点数 = reload 回执节点数）；
- **调用方 / 消费者**：面板、脚本、调度器、其他路由谁在读这些字段；
- **失败 / 空 / 缺字段 / 未知 / 恢复路径**：出错、空列表、旧记录缺字段、未知值、回滚/恢复后分别怎样不编造、不残留；
- **每项对应的负例测试**：先写测试并确认**修复前必须红**（贴命令与失败输出），实现后**修复后转绿**（贴命令与通过输出）；只写「存在测试」不算数。

影响面清单与负例测试必须至少覆盖本批四类边界：

1. **历史恢复**：通过 `/api/v1/history/restore` 恢复 history 文件后，新来源/来源文件/source.yaml/运行时节点数与 sources 视图一致且 reload 成功（不能只靠 refresh）；恢复失败回滚与无效/缺失文件分别有负例。
2. **`ipq_enabled=0` 纯度账本**：地理刷新与来源刷新自动分析只更新 geo/ip 字段，不改写 `node_quality[*].info_ts`、顶层 `last_ok_ts` 与纯度 health 账本（旧记录缺 `info_ts` 按 `ts` 语义保留）。
3. **多来源 `diff.analysis`**：两个/三个来源同批刷新时每个来源 `last_diff.analysis` 只统计自身新增，顶层为各来源之和；部分失败按来源归属；带 API/视图断言。
4. **cron 可调度性**：`0 0 31 2 *` 等语法合法但永不匹配表达式在 `normalize_cron`/`parse_cron` 校验与导入/保存/接口路径（`import_url`、`sources/cron`、`set_source_cron`）必须 400/拒绝，不落盘、不拉取、不改原 cron。

## 仓库红线（改了会出错）

- `runtime/config.yaml` 是生成的，禁止手改；`configs/source.yaml` 是合并产物，改来源走面板或 `configs/sources/` 下的单文件。
- 面板样式禁令见 README「面板样式」一节（圆角/字号/字重白名单、卡片零阴影、禁彩色主色/渐变/emoji、组件只写 `var(--*)`）；以 `pipeline.conf` 的 `gate` 实际输出为准，FAIL 一条都不行。
- `runtime/`、`configs/`、`bin/`、`.env`、`.local/` 不进提交（`.gitignore` 已挡，别用 `git add -f` 绕过）。
- 三处关键文件各管一件事：`tests/` 是行为回归，`static/app.css` 是唯一颜色来源，`server.py` 的 `panel_version()` 取面板版本（来源有 image / git / mtime 三种，见 README）。

## 交棒

- 回执第一行写「mihomo-pool 这次改 <什么>，检查见下」。
- 回执除第一行结论 + 末段 `agent-autoloop` 块之外，必须有「已加载：…」逐项按加载顺序列出本轮真正用 `skill` 工具加载过的 skill；必载项缺项不得交棒，回执与 plan 的加载记录必须一致。
- 回执必须附「影响面清单 + 负例红→绿证据」：列出每项负例测试的命令、修复前红与修复后绿的证据。
- 回执末尾按母本模板附 `agent-autoloop` 块：`events` 的 type 用 `pipeline.conf` 的 `prefix` + `.check`（与规则配置的 emits 一致）；`id` 每轮不同、含轮次号；`subject` 写事项/对象；`summary` ≤200 字；`detail` 带分支与 sha。不要只发 `notice`，也不要自己调用 `agent-autoloop emit`。
- 这一轮不 tag、不发布、不改 README 里的部署命令（属于发布轮）。
