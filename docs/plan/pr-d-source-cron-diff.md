# PR-D（item 209）：订阅链接 cron 定时刷新 + 节点 diff 增量分析/缓存清理

> 事项：item 209，RUN `81d75905-1882-4387-adf0-14477098a72e`，基线 `master` `ccef98b201a9865abd1d94ddff104f62be5eacf8`（PR-C 已合并）。
> 工作分支：`feat/pr-d-source-cron-diff`（从 `origin/master` 切出；只推 `origin`，不碰 `upstream`/`master`）。
> PR：<https://github.com/guicaiyue/mihomo-pool/pull/138>（base `master`，实现提交 `a0c8ee2`）。
> 任务书：`/home/xirizhi/.orca/bots/mihomo-pool/scratch/pr-d-spec.md`。

## 加载记录

`mihomopool-dev` → `pipeline-dev` → `leader` → `neat-freak`

## 背景与目标

主人要求：导入页 URL 订阅链接支持 cron 定时刷新（空 = 不定时更新）；到点自动重新拉取该来源；
刷新时对比原配置做节点 diff：新增节点做出口 IP / 位置 / 经纬度分析，删除的节点清掉持久缓存
（落盘文件不再含它），未变节点不重新分析；其他来源与端口条目不受影响。

## 基线（动手前实测）

- `git rev-parse HEAD` = `ccef98b201a9865abd1d94ddff104f62be5eacf8`，工作区干净。
- 门禁基线：
  - `.venv/bin/python tests/run_all.py`：**883/883 passed**（耗时约 68s，0 skip）。
  - `node tools/ui-audit.mjs`：**52 pass / 0 warn / 0 fail，14 项检查域**。
  - `node tools/contrast-check.mjs`：**42/42 过 4.5:1**。
- 路由基线：**34 唯一路径 / 35 method+path（13 GET + 22 POST）**；本轮新增
  `POST /api/v1/sources/cron` 后有意更新为 **35 路径 / 36 method+path（13 GET + 23 POST）**。
- 现有 `configs/sources.json` 无 cron/调度字段；刷新走 server `_refresh_sources`（`add_source(...,
  merge=False)` 后直接 `reload()`，未先 `rebuild_source()`）。`check_ip_quality()` 只把
  `last_delays` 为整数的节点当候选，新增无延迟节点拿不到分析。

## 方案

### 1. cron 语法与时间语义（stdlib，无第三方依赖）

- 表达式：5 字段 `分 时 日 月 周`；字段范围：分 0-59、时 0-23、日 1-31、月 1-12、周 0-7
  （0/7 都表示周日，匹配时归一成 0）。
- 支持：`*`、列表 `,`、范围 `-`、步长 `/`（如 `*/5`、`1-10/2`、`0,30`、`5/10`）。
- 不支持：名称（`MON`/`JAN`）、秒字段/6 段、`@daily` 等快捷语法、负数/零步长/空字段；遇到
  给出可读中文原因。
- 日与周同时被限制（都不是裸 `*`）时按 Vixie cron 语义取 **或**（任一满足即匹配）；只有一个受限
  时只看那一个；两者都是 `*` 则每天都匹配。
- 时区：**按服务器进程本地时区**（`time.localtime` / `time.mktime`；面板提示与 README 写明，
  生产容器跟随 NAS/系统时区）。不引入可配置时区设置。
- `cron_next_run(expr, after_ts)` 返回**严格晚于** `after_ts` 的下一个匹配分钟（当前分钟即使匹配也
  不立刻补跑，下一次为下一分钟）；最多向后找 12 年，找不到抛可读错误（如 `0 0 31 2 *`）。
- 文件/粘贴来源（无 URL）不支持 cron：设置接口明确失败（409），不混淆；导入 URL 表单可选填
  cron，非法在拉取前就 400，不落盘、不覆盖来源。

### 2. 来源状态字段与持久化（`configs/sources.json`）

每条来源新增（旧记录缺字段宽容，读成空/未运行，不编时间/0）：

| 字段 | 含义 |
| --- | --- |
| `cron` | 规范化后的 5 段表达式；`""` = 未设置（历史缺字段也是 `""`） |
| `next_run` | 下次计划时刻 epoch；无 cron 或无法计算为 `null` |
| `next_run_at` | 视图派生：服务器本地时区格式化字符串或 `null` |
| `last_attempt` | 最近一次刷新尝试完成时刻 epoch；从未尝试为 `null` |
| `last_attempt_at` | 视图派生字符串或 `null` |
| `last_run` | 最近一次成功刷新时刻 epoch；从未成功为 `null` |
| `last_run_at` | 视图派生字符串或 `null` |
| `last_status` | `never` / `running` / `ok` / `failed`；重启时残留的 `running` 归一为 `failed` 并写 `last_error` |
| `last_error` | 最近一次失败的可读原因；成功清空为 `""` |
| `last_diff` | 最近一次成功刷新的紧凑摘要（新增/删除/未变数量 + 分析摘要）；失败置 `null` |

- `sources_view()` 行内输出上述字段；`GET /api/v1/sources` 顶层增加 `timezone`（服务器本地时区
  缩写/说明）。
- 重启恢复：`_load_sources()` 宽容归一旧记录并把有 cron 的 `next_run` 重算为当前时刻之后的下一
  匹配点；`startup()` 调 `resume_cron_schedules()` 落盘。**错过窗口不补跑**：停机期间过去的
  窗口直接跳过，只跑重启后的下一未来窗口。
- 写盘失败：走 `_save_sources()` → `_persist_state` → `state_write` 记录（`sources.json` 后果
  沿用既有 `STATE_WRITE_CONSEQUENCE`）。`set_source_cron` 写盘失败**回滚内存**并回 `saved:false`
  与 `write`；刷新运行记录写盘失败在回执里带 `saved:false`/`write`，内容与运行记录可能只在
  内存，重启以盘上为准。

### 3. 调度器与单飞

- `Pool` 新增 `_cron_loop` 守护线程（`ensure_source_scheduler()`，server `main()` 与 `startup()`
  启动；`stop_source_scheduler()` 可停），每秒调 `scheduler_tick()`；`scheduler_tick(now=None)`
  可直接用假时钟同步驱动测试，不 sleep/不访问外网。
- 到点条件：来源有合法非空 `cron`、启用、`next_run` 数值且 `<= now`。到点后先算下一次
  `next_run = cron_next_run(cron, now)`（失败也推进，不卡死/不每分钟风暴），再走刷新。
- 刷新路径与手动 `POST /api/v1/sources/refresh` 共用 `Pool.refresh_url_sources()`：
  - 拉取/转换在 server 注入的 `source_fetcher` 中复用现有 `_convert_or_explain` 逻辑（URL 拉取、
    10MB 上限、Clash 校验、转换失败四种原因），**网络拉取不握全局锁**，不阻塞面板其它请求；
  - 按来源 single-flight：同一来源并发（cron 触发器与手动刷新/另一触发器）只跑一份，第二个
    等待并共享同一结果；不会并发重复拉取/转换/合并；
  - `add_source(..., merge=False)` 保留该来源已有 cron/调度字段；成功后 `rebuild_source()` 一次、
    `reload()` 一次（每轮刷新最多一次合并与重载）；
  - 失败（拉取/转换/解析失败）：不写来源文件、不重建合并，保留上次成功内容；记
    `last_attempt/last_status=failed/last_error` 并推进 `next_run`；
  - 与自动测速各用独立线程/锁（`_measure_*` vs `_source_refresh_*` vs `_ipq_run_*`），互不覆盖。
- 自动测速 `refresh_delays` 路径不变；调度器不改 settings，不需要新设置项。

### 4. 节点 diff 与缓存清理

- diff 口径：按**节点名**比较原来源文件节点集合与拉取后集合；同 sha（订阅内容未变）时
  `added=[]`、`removed=[]`、`unchanged=新集合`，不触发分析。同名但内容变化按「未变」处理
  （不重分析；只有新增名字才分析）——在面板/文档写明。
- 刷新回执每来源带 `diff`：
  `{"added": [...names], "removed": [...names], "unchanged": n, "added_count": n,
    "removed_count": n, "unchanged_count": n,
    "analysis": {"requested": n, "analyzed": n, "failed": n, "status": "none|ok|partial|fail|error",
                 "reason": "", "skipped_budget": n, "skipped_cap": n}}`；
  顶层再给聚合 `diff`（数量 + 分析摘要）。`last_diff` 持久化紧凑数量与分析摘要。
- 新增节点分析：`check_ip_quality(scope=[新增节点名])`——显式 scoped 入口，只分析 scope 内仍在
  合并池（未停用）的节点，**即使暂无延迟也作为候选**；不传 scope 时保持 item 206 原语义（只分析
  有整数延迟节点），既有测试不变。复用 `ipq.json` 三键/TTL/同 IP 缓存规则；失败/超时/预算/上限
  不编造、不阻塞来源刷新，摘要里 `failed`/`status`/`reason` 可见。刷新后把 `_geo_pending`
  置 False，避免自动线程下一拍对未变节点做全量补查。
- 删除节点清理（仅当该名字已不存在于其他来源、也不在合并池当前节点里；仍存在于其他来源/合并池
  则不清）：
  - `runtime/ipq.json`：删 `node_ip[name]`、`node_quality[name]`；该节点出口 IP 若已无任何剩余
    节点引用则删 `ips[ip]`；落盘文件断言不含已删节点名；
  - `runtime/last_delays.json`：删该节点记录并落盘；同时清进程内 `DelayCache` 对应项；
  - `runtime/disabled_nodes.json`：删该名字并落盘；
  - `runtime/node_chains.json`：删目标或中转为该名字的链式配置（以及对应内存测速证据），落盘；
  - `port_entries.json` 不动（不重写 `members`/`via`；引用已删节点的条目按既有缺失语义表现）；
  - 其他来源/设置/端口条目不受影响。

### 5. 接口与守卫（只增不改）

- 新路由 `POST /api/v1/sources/cron`：`{"id": "<来源 id>", "cron": "<表达式或空串>"}`（也认
  `{"id":..., "clear": true}` 清空）。非法 cron → 400 + 可读原因、不落盘不改原配置；来源不存在/
  非 URL 来源 → 409；成功 → `{"ok":true,"source":{...},"cron","next_run","next_run_at","saved","write"}`。
- `POST /api/v1/config/import_url` 可选字段 `cron`：拉取前校验，非法 400 且不拉取/不落盘/不覆盖；
  非空合法则写入来源并计算 `next_run`；刷新/重导入更新已有来源时保留已有 cron/调度字段。
- `POST /api/v1/sources/refresh` 结果每项新增 `cron,next_run,last_attempt,last_run,last_status,
  last_error,diff`，顶层新增 `diff`；`POST /api/v1/config/import_url` / `import_path` /
  `sources/remove` / `sources/toggle` 返回的 `source` 含调度字段（旧字段全保留）。
- 路由计数同步：35 唯一路径 / 36 method+path（13 GET + 23 POST）；更新
  `docs/API_CONTRACT.md`、`tests/fixtures/api_contract_snapshot.json`、`tests/test_contract.py`、
  `tests/test_architecture.py` 守卫、README/ARCHITECTURE/TEST_PLAN。
- `configs/sources.json` 新字段/状态结构同步 `docs/STATE_MIGRATION_MATRIX.md`、
  `tests/fixtures/state_files_snapshot.json`（字段名说明，无新文件名）、`tests/test_architecture.py`
  状态清单守卫与 `STATE_WRITE_CONSEQUENCE` 说明（沿用既有 sources.json 后果句）。旧
  `sources.json` 缺字段宽容；坏 JSON 文件沿用 `_keep_broken_state_file` 留证据。

### 6. 面板（导入页 / 来源页）

- 来源表新增「定时刷新」列（放在「门限内可用」与「订阅地址」之间，原测速两列索引不变；
  表头与空态/错误行 `colspan` 由 7 改 8；同步更新既有列头断言并在 plan 记录原因）：
  - URL 来源行有 cron 输入框（`id=cron-<来源 id>`）、保存/清空按钮；展示 cron（输入框值）、
    下次执行时间、上次尝试/结果/错误、最近刷新 diff 摘要（新增/删除/未变、分析触发/失败）；
  - 空值显示「未设置 / 未运行 / —」，不写 0 或假时刻；失败显示可读错误；
  - 非法/保存失败显示可读错误 toast，不把页面显示成已保存（写盘失败按回执错误态）。
  - 本地来源（无 URL）该列显示「—」并说明仅 URL 订阅支持。
- 导入 URL 表单新增可选 cron 输入（`#imp-cron`），`impUrl` 发送 `cron`；回执展示 cron /
  下次执行；导入失败保留旧内容并显示错误。
- 刷新回执 toast/来源行展示 diff 与分析摘要；不改节点页/端口条目功能与边界。
- 样式遵守 README「面板样式」（只用 `var(--*)`、白名单圆角/字号/字重、零阴影、无 emoji/渐变），
  过 `ui-audit` 与 `contrast-check`。
- `tests/test_panel_js.py` 新增 cron 输入/展示/错误/回执用例（含纯函数与点击接线）。

### 7. 产品体验最终检查方式与隔离触发入口

- **隔离同版本环境**：任意临时 checkout / 临时 `MPOOL_ROOT` 起的面板（同一提交、临时
  `configs/`、`runtime/`，不碰生产），或本地 `docker compose` 隔离实例。
- **安全入口**：用面板「导入 → URL 订阅导入」建一个仅自己可见的临时测试订阅（或 `file://` 不行，
  用本机临时 HTTP 服务提供 Clash YAML，如 `python3 -m http.server` 指向临时目录，仅监听
  `127.0.0.1`）；不要在面板/仓库里写死第三方外网地址。
- **缩短周期触发**：在来源行把 cron 设为 `* * * * *`（每分钟）或 `*/2 * * * *`；等下一分钟
  自动触发（无需 sleep 死等；观察面板/日志 `source refresh` 与来源行「下次执行」推进）。
- **步骤与预期**：
  1. 测试源 v1 含 `node-keep`、`node-drop`；导入并等一次自动刷新 → 来源行显示 cron、下次
     执行时间、上次尝试/结果/新增/删除/未变与分析摘要；
  2. 把临时 HTTP 目录里的 YAML 改为 v2：保留 `node-keep`、删除 `node-drop`、新增 `node-new`；
  3. 等下一次到点（或手动点「重新导入」验证同一路径）→ 回执 `新增 1 / 删除 1 / 未变 1`，
     分析摘要 `requested/analyzed/failed` 如实；`runtime/ipq.json` 的 `nodes/node_ip` 含
     `node-new` 且不含 `node-drop`（其出口 IP 无其他节点引用时 `ips` 也不含）；`last_delays.json`、
     `disabled_nodes.json`、`node_chains.json` 落盘不含 `node-drop`；端口条目文件不变；
  4. 不改订阅再等一轮 → `新增 0 / 删除 0 / 未变 2`、分析 `requested 0`，无新增外呼（看
     `runtime/ipq.json` mtime 不变或 `ipq_health.last_run_ts` 不因未变节点变化）；
  5. 填入非法 cron（如 `61 * * * *` 或 `* * *`）点保存 → 可读错误、不落盘、下次执行与旧值不变。
- **生产只读可核项**：`GET /api/v1/sources` 每行有 `cron/next_run/next_status/last_attempt/
  last_run/last_error/last_diff`；`GET /api/v1/sources` 顶层 `timezone`；来源页显示 cron 与下次
  执行时间；不触发任何写入、不修改生产配置/来源/端口。
- 发布交接按以上口径执行；本轮不 tag、不发布。

### 8. 回滚

- 代码回滚：回退本分支提交即可（来源文件新增字段旧镜像宽容忽略，旧 `sources.json` 删除新键或
  保留都按旧逻辑读取；旧镜像不会启动 cron 线程）。
- 运行态回滚：停止新面板后旧镜像按原 `configs/sources.json` 内容启动；新增字段不影响旧读取。
- 本轮只改仓库内可逆代码/测试/文档，不动 danger 区（生产端口段、NAS compose/.env/
  `MPOOL_TAG`、`deploy.sh`/`start.sh`/`stop.sh`、`MPOOL_TOKEN`/登录门禁、`bin/mihomo`、
  生产 `configs`/`runtime` 数据），不新建/轮换密钥，不对外发消息。

## Todo

- [x] T1 写 cron 解析/校验/next_run 测试（时区/边界/0-7/非法），看红后实现 `parse_cron`/`cron_next_run`
- [x] T2 写来源调度字段/旧记录宽容/重启恢复/错过窗口/写盘失败测试并实现状态与 `sources_view`
- [x] T3 写调度器假时钟触发/失败保留旧内容推进 next_run/单飞/不相干测试并实现调度线程与刷新事务
- [x] T4 写 diff 新增/删除/未变/内容未变/缓存清理/其他来源与端口条目不受影响/reload 一次测试并实现
- [x] T5 写新增节点无延迟也能分析（scope）/同 IP 复用/失败不编造/既有 item206 仍绿测试并实现
- [x] T6 写 API `/sources/cron` 成功/400/409、import_url cron、刷新结果字段与不落盘测试并实现
- [x] T7 更新契约测试/路由守卫/状态守卫/快照与 API_CONTRACT/STATE_MIGRATION_MATRIX/README/ARCHITECTURE/TEST_PLAN
- [x] T8 面板来源行 cron 输入/保存/清空/展示/错误/导入表单 cron/diff 回执与样式 + panel 测试
- [x] T9 反向验证（至少 3 处：未变重分析、删节点清缓存、非法 cron 不落盘）并还原复跑
- [x] T10 门禁三条现跑全绿 0 skip（含界面回归连跑 ≥3 次）与 plan 数字/收尾同步


## 实现与验收记录（2026-12-17）

- 基线门禁：run_all 883/883、ui-audit 52 pass/0 fail、contrast 42/42。
- 实现文件：`mihomo_mgr.py`（cron 解析/next_run、来源调度字段归一/持久化/重启恢复、调度线程与 `scheduler_tick`、`refresh_url_sources` 单飞与 diff 事务、四类缓存清理、`check_ip_quality(scope=...)`）、`server.py`（`POST /api/v1/sources/cron`、`import_url` 可选 `cron` 拉取前校验、刷新走统一 `source_fetcher`/`Pool.refresh_url_sources` 路径）、`index.html`（来源页「定时刷新」列与输入/保存/清空、下次执行/上次尝试/结果/错误/diff 摘要、导入 URL 表单 cron、刷新 toast diff 摘要）、`static/app.css`（cron 格样式，仅令牌/白名单值）、测试/夹具与文档（README/API_CONTRACT/STATE_MIGRATION_MATRIX/ARCHITECTURE/TEST_PLAN、契约与状态快照）。
- 测试增量（+24，合计 907）：`TestCronExpression` 5、`TestSourceScheduleAndScheduler` 12、`test_api` 2、`test_import_convert` 2、`TestSourceCronPanel` 2、`test_architecture` 调度字段守卫 1；既有 item 206/207 与 M0-2 守卫不弱化。
- 断言调整记录（原断言 -> 新断言及原因）：
  - `tests/test_panel_js.py::TestSourcePageText::test_sources_table_header_names_the_two_counts`：来源表列头由 7 列 `["来源","节点","进配置","测出延迟","门限内可用","订阅地址",""]` 改为 8 列并在「门限内可用」与「订阅地址」之间加入「定时刷新」；空态/错误行 `colspan` 由 7 改 8。原因：item 209 要求来源行可编辑/展示 cron、下次执行、上次尝试/结果/错误与刷新摘要；新列放在测速两列之后，保持既有两列索引与口径断言不变（等价加强）。
  - 面板测试函数抽取列表补入新函数 `sourceCronCell`（原断言不变，只是让真跑源码的被测函数集合包含新渲染函数）；新增 `TestSourceCronPanel` 2 条覆盖 cron 输入/保存/清空/空值/失败/导入表单接线。
  - 契约快照重新捕获：新增 `POST /api/v1/sources/cron` 成功/失败形状、`GET /api/v1/sources` 调度字段与 `timezone`、刷新结果调度字段/`diff`、导入来源调度字段；旧字段只增未删改语义。
- 反向验证（均先看红、还原复跑绿）：
  1. 把刷新分析从「只分析本次新增」改成「全量重分析」→ `test_diff_analyzes_only_new_purges_removed_and_keeps_other_sources` 红（`analysis.requested 2 != 4`）；还原绿。
  2. 让 `_purge_node_caches` 提前返回不做清理 → 同一用例红（`ipq["ips"]` 仍含已删节点 IP `2.2.2.2`）；还原绿。
  3. 去掉 cron 校验并允许非法表达式落盘 → `test_set_clear_invalid_cron_and_write_failure_rollback` 红（`ValueError not raised`）；还原绿。
  4. 把 scoped 分析改回只分析有延迟节点 → 同一 diff 用例红（`analysis.analyzed 2 != 0`，无延迟新增节点拿不到分析）；还原绿。
- 门禁现跑（最终以此轮实际输出为准，见下）：
  - `.venv/bin/python tests/run_all.py`：907/907 passed，0 skip，约 72s（连跑 3 次全绿）；
  - `node tools/ui-audit.mjs`：52 pass / 0 warn / 0 fail（14 项检查域）；
  - `node tools/contrast-check.mjs`：42/42 过 4.5:1。
- 产品体验最终检查方式/隔离安全入口：见上文 §7（临时 checkout/隔离实例 + 本机 `127.0.0.1` 临时 HTTP 测试源 + `* * * * *` 或 `*/2 * * * *` 缩短周期；步骤与预期：新增节点有 IP/geo 与两类落盘缓存、删除节点四类文件不含、未变节点 0 新外呼、非法 cron 不落盘；生产只读核 `/api/v1/sources` 的调度字段与 `timezone`）。
- 回滚方式：见上文 §8；本轮未触及 danger 区，不 tag/不发布、不改部署件。

## 退回修复（第2问，2026-12-17，RUN 7433）

检查退回的两条：

1. 多来源同批刷新时，每来源 `diff.analysis` 误用整批聚合值（A/B 各增 1 却都报
   requested=2/analyzed=2，未变来源也 2/2）。
   - 修：`_refresh_source_batch` 仍只对整批新增节点调用一次 `check_ip_quality(scope=...)`，
     但按每个来源的 `added` 与当前 `node_quality` 计算该来源的 `requested/analyzed/failed/
     status/reason`；未变来源为 `requested=0/analyzed=0/status=none/reason=""`；顶层
     `diff.analysis` 继续使用整批聚合值；`last_diff` 随每来源 diff 落盘。
2. `import_url` 只过 `normalize_cron`，语法合法但永不匹配的 `0 0 31 2 *` 能落盘成
   `next_run=null`（`/sources/cron` 同表达式为 400）。
   - 修：`import_url` 在拉取前除语法校验外再调 `cron_next_run` 校验可调度性，失败 400
     不拉取/不落盘；`add_source` 接收 cron 时同样先算 `next_run`（不再吞掉 `ValueError`
     写成 null），失败不新增来源/不写文件。

### 新增用例（5 条）

- `tests/test_mgr.py`：`test_multi_source_refresh_analysis_is_per_source_and_top_is_aggregate`
  （A/B 各增 1、C 未变，按来源 requested/analyzed/failed/status 与顶层聚合、last_diff）、
  `test_multi_source_partial_analysis_failure_is_attributed_per_source`（部分失败按来源归属）、
  `test_add_source_rejects_unschedulable_cron_without_side_effect`（永不匹配 cron 不新增来源/不写文件）。
- `tests/test_api.py`：`test_import_url_impossible_cron_400_without_fetch`。
- `tests/test_import_convert.py`：`test_import_url_impossible_cron_is_400_before_fetch`。

### 门禁现跑（RUN 7433）

- `.venv/bin/python tests/run_all.py`：**912/912 passed**（0 skip，约 73s）。
- `node tools/ui-audit.mjs`：**52 pass / 0 warn / 0 fail**（14 项检查域）。
- `node tools/contrast-check.mjs`：**42/42 过 4.5:1**。
- 文档同步：README、docs/API_CONTRACT.md、docs/TEST_PLAN.md、docs/ARCHITECTURE.md 与本 plan。
- 本次为后端 bug 修复（无界面/交互改动），门禁三条现跑一次全绿；本轮不 tag、不发布。
