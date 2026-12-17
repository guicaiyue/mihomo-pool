---
name: mihomopool-check
description: mihomo-pool 的检查轮：新会话核上一环交来的改动，过则交合并、不过退回开发。中台把「mihomo-pool：检查」派过来时使用。不触发：开发、合并、发布（各按对应规则与 skill）。
---

# mihomo-pool：检查

通用流程见 skill `pipeline-check`。**这里只写差异。**

## 本项目的值

- 门禁：运行仓库根 `pipeline.conf` 的 `gate`（三条一起跑，缺一条不算绿；基线是当轮命令输出，不是记忆里的数字）。
- 默认分支是 `master`：先 `git fetch origin`，这批改动用 `git diff origin/master...origin/<branch>`（三点）看，别拿 `main` 当基线（仓库没有 `main`）。

## 动面板时要多核的

- `static/app.css` 的 `:root`（亮）/ `[data-scheme="dark"]`（暗）/ `@media`（跟随系统）三块令牌都要有该变量；组件里出现字面色值就是退回项。
- 面板样式禁令与白名单见 README「面板样式」；以 `ui-audit` 的实际输出为准，不看开发轮自述。
- 改了 HTML 结构或交互：`contrast-check` 的状态 chip 要在普通行与选中行两种底上各量一次，全部 ≥ 4.5:1。
- 改了 API 或配置合并逻辑：`tests/run_all.py` 全绿只是下限，回执里要写清动了哪些接口、有没有破坏旧接口的返回字段。

## 针对本次变更的不变量/反例实验（必须）

- **独立从 diff 推导**影响面与不变量：自己看 `git diff origin/master...origin/<branch>` 推出受影响的接口/字段/聚合数/文案/刷新路径、状态文件与落盘/迁移、计数/不变量、调用方/消费者、失败/空/缺字段/未知/恢复路径，不能只读开发轮自测报告。
- **做反例实验**：至少对高危、状态、计数、刷新、历史恢复路径做一次反例实验——可临时在旧实现（修复前提交或回滚后的工作树）上运行、构造负例输入、断言旧行为会失败；记录命令、失败点与恢复后转绿的证据。没有负例红→绿证据视为未验。
- **核 plan 的影响面清单 + 负例红绿证据**：逐项对照开发轮 plan 里的影响面清单与负例测试记录，缺项或只有自述无输出 → 退回 `mihomopool.develop`。
- **必查四类边界**（缺任一项/无负例证据 → 退回 `mihomopool.develop`，写清证据与验法）：
  1. **历史恢复**：恢复成功后来源、source.yaml、运行时节点数与 sources 视图同步且 reload 成功（不能只 `refresh`）；恢复失败回滚/无效文件/缺失文件都有验证。
  2. **`ipq_enabled=0` 纯度账本**：地理刷新/自动分析只更新 geo/ip 字段，不改写旧纯度 `info_ts`、顶层 `last_ok_ts` 等纯度账本（旧记录缺 `info_ts` 按 `ts` 语义保留）。
  3. **多来源 `diff.analysis`**：按来源归属、顶层才是聚合；部分失败按来源归属；有 API/视图断言。
  4. **cron 可调度性**：`0 0 31 2 *` 等语法合法但永不匹配表达式在导入/保存/接口路径（`normalize_cron`/`parse_cron` 校验、`import_url`、`sources/cron`、`set_source_cron`）必须 400/拒绝且不落盘、不拉取、不改原 cron。
- **核交棒回执**：「已加载：…」逐项列出实际加载的 skill 且与 plan 加载记录一致，必填块齐全；缺任一项按缺凭据退回 `mihomopool.develop`。

## 本机跑不了的（写「未验」，不要说通过）

- 真实出口连通性：端口条目四种模式（`random` / `sticky` / `specify` / `chain`）的真实出网与「测通」（`POST /api/v1/portentries/probe`）需要真实订阅与节点才能验；本机没有运行中的 pool 时不验。
- 面板登录全流程（真 Token 输入、localStorage 记忆、刷新重开）与浏览器主题首帧不闪：没有浏览器会话，只能读代码 + 跑静态检查。
- `bin/mihomo` 内核升级后的实际加载与测速：本机不重装、不动生产 pool。
- 上线本身：这一轮**不碰 NAS 生产**（不 SSH、不 `up -d`、不改它的 compose/.env）。生产在 NAS 上用 docker-compose 跑镜像，**上线是发布轮打 `v*` tag 触发的**（合并 master 只跑门禁 + 镜像 build/冒烟，不推镜像、不碰生产）；检查轮要核「线上跑的是哪个 sha」只走只读——`curl -s -H "Authorization: Bearer $MPOOL_TOKEN" http://<nas>:8006/api/v1/status` 的 `panel_version`，或 NAS 上容器镜像 tag / compose `.env` 的 `MPOOL_TAG`，正常等于最近一个已发布 tag 的 sha；你验的这批要等发布轮打 tag 后才会成为线上那一版。
- CI：`.github/workflows/ci.yml` 在 PR 上跑同一套门禁（`docker.yml` 另跑镜像构建冒烟），但它替不了上面这些——本机证明不了的，仍逐条写「未验」。

## 结论

- 合并只是进集成线；真正放行生产的是发布轮打 `v*` tag，所以这里通过的门禁会在打 tag 时再被 CI 跑一遍。
- 通过 → 发 `mihomopool.merge`（detail 带分支名与 sha；本项目的检查规则通过事件是 merge，不是母本的 `publish`）；不合格 → 发 `mihomopool.develop` 退回，写清第几条、证据、怎么验。
