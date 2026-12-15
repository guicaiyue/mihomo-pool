---
name: mihomopool-check
description: mihomo-pool 的检查轮：新会话核上一环交来的改动，过则交合并、不过退回开发。
---

# mihomo-pool：检查

通用流程见 skill `pipeline-check`。**这里只写差异：具体门禁命令与基线。**

## 本项目的值

- 门禁：`pipeline.conf` 的 `gate`——`.venv/bin/python tests/run_all.py && node tools/ui-audit.mjs && node tools/contrast-check.mjs`。三条都 exit 0 才算过，缺一条不算绿；基线是命令输出，不是记忆里的数字。
- 默认分支是 `master`：这批改动用 `git diff master...origin/<branch>`（三点）看，别拿 `main` 当基线（仓库没有 `main`）。

## 动面板时要多核的

- `static/app.css` 的 `:root`（亮）/ `[data-scheme="dark"]`（暗）/ `@media`（跟随系统）三块令牌都要有该变量；组件里出现字面色值就是退回项。
- 圆角/字号白名单、卡片零阴影、禁彩色主色/渐变/emoji：以 `ui-audit` 的实际输出为准，不看开发轮自述。
- 改了 HTML 结构或交互：`contrast-check` 的状态 chip 要在普通行与选中行两种底上各量一次，全部 ≥ 4.5:1。
- 改了 API 或配置合并逻辑：`tests/run_all.py` 全绿只是下限，回执里要写清动了哪些接口、有没有破坏旧接口的返回字段。

## 本机跑不了的（写「未验」，不要说通过）

- 真实出口连通性：7890 固定 / 7891 轮换 / 7892 粘性要真实订阅与节点才能验；本机没有运行中的 pool 时不验。
- 面板登录全流程（真 Token 输入、localStorage 记忆、刷新重开）与浏览器主题首帧不闪：没有浏览器会话，只能读代码 + 跑静态检查。
- `bin/mihomo` 内核升级后的实际加载与测速：本机不重装、不动生产 pool。
- 上线本身：这一轮**不碰 NAS 生产**（不 SSH、不 `up -d`、不改它的 compose/.env）。生产在 NAS 上用 docker-compose 跑镜像，**上线是发布轮打 `v*` tag 触发的**（合并 master 只跑门禁 + 镜像 build/冒烟，不推镜像、不碰生产）；检查轮要核「线上跑的是哪个 sha」只走只读——`curl -s -H "X-Token: $MPOOL_TOKEN" http://<nas>:8006/api/v1/status` 的 `panel_version`，或 NAS 上容器镜像 tag / compose `.env` 的 `MPOOL_TAG`，正常等于最近一个已发布 tag 的 sha；你验的这批要等发布轮打 tag 后才会成为线上那一版。
- CI：`.github/workflows/ci.yml` 在 PR 上跑同一套门禁（`docker.yml` 另跑镜像构建冒烟），但它替不了上面这些——本机证明不了的，仍逐条写「未验」。

## 结论

- 合并只是进集成线；真正放行生产的是发布轮打 `v*` tag，所以这里通过的门禁会在打 tag 时再被 CI 跑一遍。本规则 emits 只有 merge/develop，不发 `publish`。
- 通过 → 发 `mihomopool.merge`（detail 带分支名与 sha）；不合格 → 发 `mihomopool.develop` 退回，写清第几条、证据、怎么验。
