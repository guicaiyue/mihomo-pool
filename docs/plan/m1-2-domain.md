# item 229（RFC M1-2）：纯领域抽取与差分

> 分支 `refactor/m1-2-domain`，从 `origin/master` `b594731bf6cd4e13a367cbd54c10a019db19e233`
> （`merge: refactor/m1-1-composition-root（检查通过）`）切出。
> 只做 RFC M1-2：把 config/常量与纯派生、评分/可用性、entry plan、country zone、格式/视图模型
> 的**纯逻辑**抽到 `mihomo_pool/domain/`，旧 `Pool` 方法改成薄委托，并用旧/新差分测试锁定行为。
> 不做 M2 Store/迁移/切换、不改状态文件读写与锁/线程/网络/controller、不改 API 路由/响应形状/
> 默认值/端口段、不改前端、不删旧代码/旧写路径、不修长锁、不加第三方依赖，不 tag/不发布，
> 不碰生产/NAS/危险区（`Dockerfile`、`start.sh`、`stop.sh`、`deploy.sh`、`deploy/`、
> `bin/mihomo`、`configs/`、`runtime/`、`.env`、`index.html`、`static/`）。

## 加载记录

`mihomopool-dev` → `pipeline-dev` → `leader`（pipeline-dev 要求分析阶段加载）→
`neat-freak`（交棒前的知识收尾）。`pipeline.conf` 没有 `memory` 键 → 不涉及 Horon 记忆读写。

## 基线（改前实测）

- `git log --oneline -1` = `b594731`；`git merge-base --is-ancestor b594731 HEAD` → 是祖先，通过。
- `origin/master` 最新即 `b594731`（M2-1 尚未合入，故基线取 M1-1 合并提交）。
- 改前门禁（本 worktree 现跑）：`tests/run_all.py` → **1007/1007 passed，0 skipped，82.5s**；
  `node tools/ui-audit.mjs` → 52 pass / 0 warn / 0 fail；`node tools/contrast-check.mjs` → 42/42；
  `node tools/panel-nodes-smoke.mjs` → 全部 OK。
- 改前规模：`mihomo_mgr.py` **9800 行**；`server.py` 47 行；`mihomo_pool/domain/` 只有空 `__init__.py`。
- 工具链：本 worktree **没有** `.venv`、没有 `bin/mihomo`。按任务书允许的方式：
  Python 用主检出 `/home/xirizhi/Projects/mihomo-pool/.venv/bin/python`（3.14.10）；
  `bin/mihomo` 与 `bin/sing-box.tar.gz` 从主检出**软链**到本 worktree `bin/`
  （`.gitignore` 已挡 `bin/`，**不提交**）。
- `tests/test_architecture.py` 的未来包守卫（模块 ≤1000 行 / 函数 ≤80 行 / domain 禁 IO 与时钟 /
  依赖方向 / 无 import 副作用 / 模块级赋值必须是纯表达式）**已生效**（M1-1 包已存在），
  本轮新增模块必须满足——它也是本轮的实现红线（见「红→绿」）。

## 目标与边界

做：

1. `mihomo_pool/domain/` 下新增 **9 个**模块（沿用 M1-1 已确定的层名 `domain`，不新起层名）：

   | 模块 | 收什么 | 行数 |
   | --- | --- | --- |
   | `errors.py` | `PoolError` 及 5 个子类（由 `mihomo_mgr` 再导出，保持身份与文案） | 29 |
   | `config.py` | 端口段/模式/测速 URL 常量、`STATE_FILE_CONSEQUENCE`、`default_settings()`、`clean_country_bindings`、`parse_port_range`、`backoff_delay`、`size_text`、`keywords_*` | 170 |
   | `geo.py` | `COUNTRY_*` 三张只读表（`MappingProxyType`）、`haversine_km`、`name_region_hint`、`country_code`、`country_label` | 137 |
   | `quality.py` | `quality_tags`、`node_availability`、`auto_test_counts`、`stable_index`、`num_or_none`/`finite_ts_or_none`、IPQ 一组（打分/来源标注/地理三态） | 234 |
   | `entries.py` | `normalize_entry`、`delay_state`、`entry_plan`、`entry_password`、`specify_users`、`phase2_doc`（4 种 mode 的文档变换）、`entry_reasons`/`reasons_log`/`entry_skip_reasons` | 452 |
   | `zones.py` | `zone_threshold`、`parse_zone_threshold`、`country_groups`、`country_totals`、`allocate_zone_port`、`zone_plan`、`zone_entry`/`zone_entries`、`preview_rows`、`zone_rows` | 184 |
   | `listeners.py` | `LISTENER_*` 四态 + `listen_note`（给面板 title / warn_reason 的人话） | 34 |
   | `sources.py` | `content_meta`、`source_meta_record`、`source_meta`（`ts_source` 三态）、`source_schedule_view`、`source_row`、`sources_totals` | 187 |
   | `views.py` | `chain_state`、`probe_view`、`entry_members_state`、`entry_stale_users`、`members_state`/`ready_note`、`entry_credentials`、`port_entry_row`、`node_row`、`node_chain_row`、`delay_rank`/`merge_rows`/`dedupe_rows`/`node_row_key`、`status_cache_counts`、`enabled_entries_count` | 416 |

   合计 1844 行（含 `__init__.py` 1 行），最长函数 74 行（`views.merge_rows`），最长模块 452 行。
2. 旧 `mihomo_mgr.Pool` 与模块级函数改为薄委托：**返回值 / 异常类型 / 错误文案 / 排序 /
   边界字节级不变**。`mihomo_mgr.py` 9800 → **8553** 行。
3. domain 只收「已读出的数据 + 注入的时钟/ID/随机/端口占用探测结果」：不 import `os`/`io`/
   `pathlib`/`socket`/`threading`/`subprocess`/`urllib`/`sqlite3`/`tempfile`/`shutil`/`glob`/
   `ssl`/`yaml` 等，不直接调 `time.*`/`open`/`os.getenv`。

不做：不接 Store/SQLite；不改任何状态文件读写/锁/线程/网络/controller；不改 API 路由/响应
形状/默认值/端口段；不改前端；不删旧代码/旧写路径（M5-1 才收）；不修长锁；不新增第三方依赖。

### 注入约定（domain 不碰的四件事）

时间 / 随机 / ID / 端口占用这几件一律由调用方注入，**传值或传 callable 都行，domain 不许自己取**：

| domain 函数 | 注入的东西 | 注入者 |
| --- | --- | --- |
| `entries.delay_state(..., when_text)` | 「这批测速是哪一刻的」那句后缀 | `Pool._delays_when_text(stamp)` |
| `entries.phase2_doc(..., eff, resolve_path, apply_node_chains, chargers…)` | 最短路径、自动链式代理合成、凭据派生、listener 基线 | `Pool`（`_ensure_path_proxy` / `resolve_path` / `_entry_password` / `_specify_users` / `_probe_listener` + `_local_listeners`） |
| `zones.allocate_zone_port(..., busy)` | 宿主端口占用探测（`socket.bind`） | `host_port_busy` |
| `views.chain_state(..., now_ts, age_text)` | 当前时刻与「多久前」的文案 | `time.time()` / `Pool._age_text` |
| `views.port_entry_row(..., now_ts, age_text, entry_password_fn, specify_users_fn)` | 同上 + 凭据派生 | `Pool` |
| `sources.source_meta(..., meta_stamp, age_since)` | epoch → 本地时间串、距今秒数 | `Pool._meta_stamp` / `Pool._age_since` |
| `sources.source_schedule_view(..., epoch_text, cron_valid)` | 同上 + cron 合法性（`parse_cron` 仍在 `mihomo_mgr`） | `Pool` |

## 影响面清单（grep/AST 实测）

### 1. 抽取函数与其调用方（`Pool` 委托前后）

| domain 函数 | 旧符号 | 旧调用方（实测） |
| --- | --- | --- |
| `config.default_settings()` / `DEFAULT_SETTINGS` | `mihomo_mgr.DEFAULT_SETTINGS` | `Pool._load_settings`、`update_settings_with_report`、`_zone_threshold`；`tests/test_mgr.py` 34 处 `dict(m.DEFAULT_SETTINGS)`、`test_api.py`、`test_contract.py` 的 FakePool |
| `config.clean_country_bindings` | 同名模块级函数 | `_load_settings`（宽容）、`update_settings_with_report`（严格） |
| `config.state_file_consequence` | 同名模块级函数 | `_read_state_json`（`state_reports`/`status.state_errors` 的 `consequence` 字段）；旧签名收**完整 path**，包装层取 basename 后转 domain |
| `config.parse_port_range` | 同名模块级函数 | `_load_port_range`（`file`/`env` 两路） |
| `config.backoff_delay` | 同名模块级函数 | `_supervise`（内核看护退避）、`_auto_loop`（自动测速退避） |
| `config.size_text` | 同名模块级函数 | `_last_prune`、`_history_usage`、`_prune_history`、`_rotate_core_log`、`logs_view` 等 8 处 |
| `config.keywords_split` / `keywords_match` | 同名模块级函数 | `nodes_view` 的 `match` 字段 |
| `quality.quality_tags` | 同名模块级函数 | `nodes_view` 的 `tags` 字段 |
| `quality.node_availability` | 同名模块级函数 | `entries.delay_state`、`views.node_row` 的 `available`/`availability` |
| `quality.auto_test_counts` | 同名模块级函数 | `views.status_cache_counts`、`_auto_loop` 的 `last_auto_test` |
| `quality.stable_index` | 同名模块级函数 | `pick`（指定账号稳定选节点） |
| `geo.name_region_hint` / `country_code` / `country_label` | 同名模块级函数 | `country_code` ← `Pool._node_country`、`node_geo`；`country_label` ← `save_port_entry`/`_reject_auto_entry`/`zones.zone_row`/`preview_rows`/`zone_entry` |
| `geo.haversine_km` | 同名模块级函数 | `suggest_chains`、`resolve_path` |
| `quality.ipq_*`（`ipq_asn_kw`/`ipq_scored_parts`/`ipq_score`/`ipq_score_sources`/`ipq_record_sources`/`ipq_info_geo_ts`/`ipq_geo_complete`/`ipq_risk_label`） | 同名模块级函数（`_ipq_scored_parts` 保留私有别名） | `_check_ip_quality_impl`、`_ipq_query`、`ipq_health_view`、`_load_ipq` |
| `entries.normalize_entry` | `Pool._normalize_entry` | `_load_port_entries`、`save_port_entry`、`repair_port_entry`、测试 |
| `entries.delay_state` | `Pool._delay_state` | `entries.entry_plan` 的 chain 提示 |
| `entries.entry_plan` | `Pool._entry_plan` | `port_entries_view`、`_resolve_pick_entry`、`_phase2_doc` |
| `entries.specify_users` / `entry_password` | `Pool._specify_users` / `Pool._entry_password` | `_phase2_doc`、`port_entries_view` 的 `credentials`、`pick` |
| `entries.phase2_doc` | `Pool._phase2_doc` 的文档变换部分 | `apply_port_entries` ← `reload`/`sync_country_zones` |
| `entries.entry_reasons` / `reasons_log` / `entry_skip_reasons` | `Pool._entry_reasons` / `_reasons_log` / `port_entries_view` 的 `skipped` 推导 | `_phase2_doc` 回执、`port_entries_view` |
| `zones.zone_threshold` / `parse_zone_threshold` | `Pool._zone_threshold` / `_parse_zone_threshold` | `zones_view`、`preview_country_zones`、`sync_country_zones` |
| `zones.node_country` / `country_groups` / `country_totals` | `Pool._node_country` / `_country_groups` / `_country_totals` | `zones_view`、`preview_country_zones`、`sync_country_zones` |
| `zones.allocate_zone_port` / `zone_plan` | `Pool._allocate_zone_port` / `_zone_plan` | `preview_country_zones`、`sync_country_zones` |
| `zones.zone_entry` / `zone_entries` / `preview_rows` / `zone_rows` | `sync_country_zones` 与 `preview_country_zones` / `zones_view` 的行构造 | 同上 + `port_entries_view` 传给 `zones_view` 的 listener 证据 |
| `listeners.listen_note` | `_listen_note` | `views.port_entry_row` 的 `bind_note`、`zones.zone_rows` 的 `listen_note` |
| `views.chain_state` / `probe_view` | `Pool._chain_state` / `port_entries_view` 的 `probe` 派生 | `port_entries_view` |
| `views.entry_members_state` / `entry_stale_users` / `members_state` / `ready_note` | `Pool._entry_members_state` / `_entry_stale_users` / `port_entries_view` 的三态推导 | `port_entries_view` |
| `views.entry_credentials` / `port_entry_row` | `port_entries_view` 的行构造 | `port_entries_view`（`GET /api/v1/portentries`） |
| `views.node_row` / `node_chain_row` / `delay_rank` / `merge_rows` / `dedupe_rows` / `node_row_key` | `nodes_view` 行构造、`Pool._node_chain_row_info`、同名 `Pool` 方法 | `nodes_view`（`GET /api/v1/nodes`）、`set_node_chain`、`node_chains_view` |
| `views.status_cache_counts` / `enabled_entries_count` | `status` 的四个缓存计数与 `port_entries` 计数 | `status`（`GET /api/v1/status`） |
| `sources.content_meta` / `source_meta_record` / `source_meta` / `source_meta_view` | `Pool._content_meta` / `_source_meta_record` / `_source_meta` / `source_meta_view` | `_scan_source_meta`、`import_source`、`_source_refresh_batch`、`status.source` |
| `sources.source_schedule_view` / `source_row` / `sources_totals` | `Pool._source_schedule_view` / `sources_view` 的行构造与聚合 | `sources_view`（`GET /api/v1/sources`） |
| `errors.*` | `mihomo_mgr.PoolError` 等 5 个异常类 | 全仓库 `except PoolError`；`server.py`、`tests/*` |

### 2. 读写/刷新路径（本轮都不改，只记录归属）

- `DEFAULT_SETTINGS`：读 `runtime/settings.json`（`_load_settings` 以它为默认值合并）→
  写 `update_settings_with_report`（严格校验）→ 消费方 `_zone_threshold`/`nodes_view`/
  `sources_view`/`status`/`_auto_loop`/`apply_port_entries`。**默认值 12 键与顺序不变**。
- `clean_country_bindings`：读 `settings.country_bindings`（宽容）/ 写（严格，整体替换新 dict）；
  刷新路径：`sync_country_zones` 每轮用 `zone_plan` 产出的新 dict 整体替换（绝不原地改）。
- `_normalize_entry`：读 `runtime/port_entries.json`（`_load_port_entries`，去重按端口、排序按端口）
  / 写 `_save_port_entries`；`apply` 路径 `apply_port_entries` → `_phase2_doc`。
- `_entry_plan`：消费 `port_entries`+`node_list`+`port_range`+`node_chains`+可见延迟；
  产出 `plan/skips/skip_kinds`，被 `port_entries_view`（GET）与 `_phase2_doc`（apply/reload）共用。
- `preview_country_zones` / `sync_country_zones`：预览**零写入**；同步写 `port_entries`+`settings`
  并 `apply_port_entries`，失败回滚（本轮只把纯分配/阈值/成员计算搬走，写盘与回滚留在 `Pool`）。
- `port_entries_view` / `sources_view`：`GET /api/v1/portentries` / `GET /api/v1/sources`；
  **字段名、顺序、None 语义一字不动**；listener 探测、controller 读 `/proxies`、`time.time()`
  仍留在 `Pool`（这三件都是 IO/时钟）。
- `status`/`health`：`GET /api/v1/status`、`/health`；纯派生（`cache_fresh`/`cache_stale`/
  `cache_measured`/`cache_usable`、`port_entries` 计数）搬到 domain，
  内核探活/进程/写盘证据留在 `Pool`。
- `_source_meta*` / `ts_source` 三态（`record` / `file` / `None`）：`_scan_source_meta`（启动）、
  `import_source`（导入）、`_source_refresh_batch`（刷新）、`status.source`；时间来源只认
  `runtime/source_meta.json` 记录与 `source.yaml` mtime，**给不出就是 None（不写 0）**。

### 3. 计数/不变量（改完必须仍成立）

- `port_entries_view.delays_ts/delays_age_s` 与 `nodes_view`/`sources_view`/`status.cache_ts`
  **同源同刻**（都出自 `_visible_delays_with_ts`）。
- `status.port_entries` = 启用条目数；`status.node_count` = 运行时节点数；
  `sources_view.runtime_node_count - merged_total = count_diff`（任一边未知 → 三个都按 None）。
- `auto_test_counts`：`measured`（有整数延迟）与 `usable`（未停用且 ≤ `max_ms`）是两个口径，
  不许互相顶替。
- `zones_view`/`preview_country_zones`：预览报的端口 == 同步真会用的那批（共用 `zone_plan`）。
- `ENTRY_MODES`/`DEFAULT_SETTINGS` 键集合与顺序不变；`merge_rows` 的延迟只取未停用别名（item 84）。
- chain 条目生死只认「via 在不在本次名单」；测速不达标只写提示，**不改出口路径**（线上 20004）。

### 4. 受影响测试（逐条说明改动）

只改了两条**守卫的证据来源**，判据与文案一字未动：

| 测试 | 改什么 | 为什么必须改 |
| --- | --- | --- |
| `test_panel_js.TestGlobeWiring.test_backend_gives_geo` | 读的文件从 `mihomo_mgr.py` 改为 `mihomo_mgr.py` + `mihomo_pool/domain/views.py` 拼接 | 节点行的键（`"geo"`/`"geo_source"`）随 item 229 搬到 `domain/views.py:node_row`，原文件里不再有这两个字面量。断言内容（`"geo": geo`、`"geo_source": geo_source`、`def node_geo(`）与失败文案没变 |
| `test_composition_root.TestImportSideEffectGuards.test_import_server_and_package_in_clean_cwd_has_no_side_effects` | 期望模块数 `21` → `30` | 包内新增 9 个 domain 模块；这条断言要的是「包内每个模块在干净 cwd 里无副作用导入」，模块数只是确认探测跑过。判据（`ok: True`、无写盘、sentinel 不变）没动 |

`tests/run_all.py` 的 `modules` 列表追加 `test_domain_m1_2`（原 16 个一个没少，
`test_architecture` 里那条「原测试模块被删」的守卫照旧通过）。

## 旧/新差分覆盖矩阵（`tests/test_domain_m1_2.py`，54 条）

差分做法：同一批输入同时喂给 **(a) `b594731` 语义的参考实现**（在测试内按改前源码逐字复刻的
`_ref_*` 函数，只把 `self.xxx` 换成参数，判据/分支顺序/文案一字未改）与 **(b) domain 新函数**，
逐项断言相等——不用新函数自己证自己，也不用 `BASE_SHA` 现场 checkout。夹具含空 / 缺字段 /
非法 / 重复 / 越界 / 中文名 / `"x"` / 已解析的坏 JSON 数据 / 停用 / 超阈值。

| 测试类 | 覆盖 | 断言什么 |
| --- | --- | --- |
| `TestFixtureSanity` | 夹具自检 | 夹具真的走到停用、越界、`via_dead`、`landing_dead`、「未测速」这些分支（否则后面的差分是空转） |
| `TestConfigAndGeoDifferential` | `parse_port_range` 11 组、`size_text` 10 组（含 `None`/`"abc"` 抛同一异常）、`backoff_delay` 5 组、`keywords_*`、`clean_country_bindings` 宽容/严格、`state_file_consequence` 整路径、`default_settings()` 每次新 dict、`COUNTRY_*` 只读且与 `mihomo_mgr` 同值、中文/两位码/英文名三种写法折同一把键 | 返回值 + 异常类型 + 文案逐项相等 |
| `TestQualityDifferential` | `node_availability`（8 延迟 × 停用 × 测过）、`auto_test_counts`（含缓存里已删节点）、`quality_tags` 11 组、`stable_index`、`num_or_none`/`finite_ts_or_none`、IPQ 打分 14 组（含 `company` 嵌套、四源齐全、风险边界）、`ipq_record_sources`/`ipq_info_geo_ts`/`ipq_geo_complete`/`ipq_risk_label` | 同上；`ipq_score_sources` 至少 1 个源（ip-api 恒在） |
| `TestEntriesDifferential` | `normalize_entry` 10 组（含 `mode` 大小写、成员去重、`auto_country` 白名单、超长 name/note、`enabled` 假值）、`delay_state` 全分支文案、`entry_password`/`specify_users`（中文名/重名/超长）、`entry_plan` 3 名单 × 2 停用 × 2 链式状态、chain 测速说死仍生成只记提示 | 返回值 + 键顺序（JSON 原样透出） |
| `TestZonesDifferential` | `zone_threshold` 7 组、`parse_zone_threshold` 8 组（含 49/10001 抛同一句）、`country_groups`/`country_totals`、`allocate_zone_port`（绑定复用/他人占口/端口用满）、`zone_plan`（手工条目占口、旧自动口冲突、绑定表整体替换）、`zone_entries` 排序与身份、`preview_rows`/`zone_rows`（含 `listen_note`） | 同上 |
| `TestViewsDifferential` | `chain_state` 7 组（TTL 内/外、测通真假）、`entry_members_state`/`ready_note`/`entry_stale_users`、`delay_rank`/`node_row_key`（整表排序逐位相同）、`merge_rows`/`dedupe_rows`（含全停用、无 IP 行不合并、item 84 延迟只取未停用别名）、`node_row`（`"x"`/None 不漏给接口）、`port_entry_row`（键顺序、`listener_state` 待回填）、`node_chain_row` | 同上 |
| `TestSourcesDifferential` | `source_meta` 三态（`record`/`file`/`None`）、`source_meta_record`（只有字符串/解析不回来/布尔 `imported_ts`）、`source_schedule_view`（无效 cron 时 `next_run` 为 None）、`source_row`（`missing` 时 6 个计数全 None、超时不算测出）、`sources_totals`（有源读不到时合计 None） | 同上 |
| `TestPhase2DocDifferential` | 4 种 mode 的组/listener/规则、`POOL-*` 清理不碰别人的组、listener 基线排最前、sticky 不写 `proxy` + `IN-USER`/`IN-PORT`、specify 带逗号名不进规则、chain 落点复制 + `dialer-proxy`、落点不在 `proxies` 时明确跳过、探测组剔除无效链式节点 | 整份 doc 的组/listener/规则与 `made`/`skips` |
| `TestDelegationIsThin` | 21 个模块级符号是 domain 的那个对象（`is`）、5 个异常类身份一致、`SOURCE`/`COUNTRY_*`/`POOL_PREFIX` 共享而非复制、13 个 `Pool` 方法的源码里确实是 `_domain_*.fn` 调用 | 抽取而非复制 |
| `TestDomainHasNoIo` | 检测器自证（`import os`/`open()`/`time.time()`/`os.getenv()`/线程/模块级 `dict`/`list`/`set`/推导式/`set()` 9 种反例都要被抓）+ 真模块全清 + domain 不许反向 import `mihomo_mgr` 或非 domain 层 | 红线 |

## 红→绿

**顺序偏离，如实记录**：本轮先实现 domain 再补差分用例，没有严格「先写用例看它红」。
抵消它的是三类**真实红**（不是摆设的反例）：

1. **架构守卫先红**：`tests/test_architecture.py::test_scale_budget_modules_and_functions`
   在实现期抓到 `mihomo_pool/domain/entries.py:entry_plan 超过 80 行预算（97 行）` →
   拆出 `_filter_members` / `_member_chain_bad` / `_chain_plan` 三个纯辅助，`entry_plan` 降到 62 行后转绿。
2. **既有守卫转红**：委托落地后 `test_panel_js.test_backend_gives_geo`
   （`节点视图不再回 geo，地球仪拿不到坐标`）与 `test_composition_root`
   （`{'ok': True, 'modules': 21} != {'ok': True, 'modules': 30}`）两条真的红了——
   它们是**行为真的搬走**的证据，不是测试放松。两条都只改证据来源/模块计数（见上表）。
3. **红线检测器自证**：`TestDomainHasNoIo.test_detector_catches_synthetic_violations` 先证明
   「往 domain 里塞 `import os` / `open()` / `time.time()` / `os.getenv` / 线程 / 模块级可变容器
   都会被抓」，再断言真模块一个都没有。这条在本轮开发中真的抓到了我自己的检测器漏洞
   （`CACHE = set()` 是 `Call` 不是 `Set` 字面量，第一版漏判），已补 `MUTABLE_BUILDERS`。

## 门禁实测（改后，本 worktree 现跑）

| 门禁 | 改前 | 改后 |
| --- | --- | --- |
| `tests/run_all.py` | 1007/1007 passed，0 skipped，82.5s | **1061/1061 passed，0 skipped，82.2s**（+54 条差分/红线） |
| `node tools/ui-audit.mjs` | 52 pass / 0 warn / 0 fail | 52 pass / 0 warn / 0 fail |
| `node tools/contrast-check.mjs` | 42/42 过 4.5:1 | 42/42 过 4.5:1 |
| `node tools/panel-nodes-smoke.mjs` | OK | OK（testAll / runNodeTest / release / conflict） |
| `tests/run_fast.py`（新增） | — | **81/81 passed，1.45s**（≤3s 目标） |
| `tests/test_architecture.py` | 18/18 | 18/18（含 9 个新模块的规模/依赖/无 IO） |
| 四类边界（回归确认） | — | `TestCountryZones` / `TestIpqHealth` / `TestMultiSource` / `TestCronExpression` / `TestHistoryGrowth` / `TestSourceMetaTellsWhenItCameIn` / `TestSourceScheduleAndScheduler` / `TestSourceConsistency` 共 **128 条 OK** |

## 回滚方式

- 整体：`git revert <head>`（domain 模块是新增文件，旧入口只是薄委托）。
- 逐函数：把 `Pool.<m>` 的委托体换回 `b594731` 的旧实现（`git show b594731:mihomo_mgr.py`）；
  该函数对应的 domain 模块在没有其他调用方后可直接删除。
- 两条守卫测试的改动与 `run_all.py` 的注册可一并回滚，不涉及运行代码。

## 自主执行依据

project-owner §7「项目内可逆改动」：新增纯函数模块 + 旧入口薄委托 + 差分测试，全部在本仓库内
可逆、不触碰生产/NAS/危险区，按 RFC M1-2 与 `docs/PR_PLAN.md` 的 dev/check/merge 环节推进。

## 未触 danger 证明

`git diff --numstat`（改后，跟踪文件）：

```
218  1465  mihomo_mgr.py
  1     1  tests/run_all.py
  4     1  tests/test_composition_root.py
  6     1  tests/test_panel_js.py
```

（`mihomo_mgr.py` 净 −1247 行：9800 → 8553。）

新增文件：`mihomo_pool/domain/{errors,config,geo,quality,entries,zones,listeners,sources,views}.py`、
`tests/test_domain_m1_2.py`、`tests/run_fast.py`、`docs/plan/m1-2-domain.md`。
不含 `Dockerfile`/`start.sh`/`stop.sh`/`deploy.sh`/`deploy/`/`bin/mihomo`/`configs/ports.conf`/
`configs/`/`runtime/`/`.env`/`index.html`/`static/`；`bin/`（内核软链）被 `.gitignore` 挡住，未进暂存区。

## todo

- [x] 基线测量（门禁三条 + 用例数 + 耗时）记入本文件
- [x] 影响面清单落地（按实际模块名校正：zone → `zones.py`、source → `sources.py`、listener → `listeners.py`）
- [x] `tests/test_domain_m1_2.py` 差分 54 条 + 红线（顺序偏离已在「红→绿」如实记录）
- [x] `domain/errors.py` + `domain/config.py`
- [x] `domain/geo.py`
- [x] `domain/quality.py`
- [x] `domain/entries.py`（含 `phase2_doc` 文档变换，按 mode 拆 4 个 builder）
- [x] `domain/zones.py` + `domain/listeners.py`
- [x] `domain/views.py` + `domain/sources.py`
- [x] 旧入口薄委托，返回值/异常/文案/排序字节级不变（`run_all` 1061 条含全部既有断言）
- [x] `tests/run_fast.py`（81 条 / 1.45s）并登记 `run_all.py`
- [x] 门禁全绿 + 文档同步
