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
   | `entries.py` | `normalize_entry`、`delay_state`、`entry_plan`、`entry_password`、`specify_users`、`phase2_doc`（4 种 mode 的文档变换）、`entry_reasons`/`reasons_log`/`entry_skip_reasons` | 474 |
   | `zones.py` | `zone_threshold`、`parse_zone_threshold`、`country_groups`、`country_totals`、`allocate_zone_port`、`zone_plan`、`zone_entry`/`zone_entries`、`preview_rows`、`zone_rows` | 184 |
   | `listeners.py` | `LISTENER_*` 四态 + `listen_note`（给面板 title / warn_reason 的人话） | 34 |
   | `sources.py` | `content_meta`、`source_meta_record`、`source_meta`（`ts_source` 三态）、`source_schedule_view`、`source_row`、`sources_totals` | 187 |
   | `views.py` | `chain_state`、`probe_view`、`entry_members_state`、`entry_stale_users`、`members_state`/`ready_note`、`entry_credentials`、`port_entry_row`、`node_row`、`node_chain_row`、`delay_rank`/`merge_rows`/`dedupe_rows`/`node_row_key`、`status_cache_counts`、`enabled_entries_count` | 416 |

   合计 1866 行（含 `__init__.py` 1 行），最长函数 74 行（`views.merge_rows`），最长模块 474 行。
2. 旧 `mihomo_mgr.Pool` 与模块级函数改为薄委托：**返回值 / 异常类型 / 错误文案 / 排序 /
   边界字节级不变**。`mihomo_mgr.py` 9800 → **8566** 行。
3. domain 只收「已读出的数据 + 注入的时钟/ID/随机/端口占用探测结果」：不 import `os`/`io`/
   `pathlib`/`socket`/`threading`/`subprocess`/`urllib`/`sqlite3`/`tempfile`/`shutil`/`glob`/
   `ssl`/`yaml`，也不 import `time`/`datetime`/`random`/`uuid`/`secrets`/`importlib`/`logging`/
   `platform`/`getpass`/`sys`；不直接调 `time.*`/`open`/`os.getenv`/`random.*`/`uuid.uuid4`/
   `secrets.token_hex`/`importlib.import_module`（后两组是 check-m1-2 指出的守卫缺口，本轮补上，
   两个守卫（`tests/test_domain_m1_2.py` 与 `tests/test_architecture.py`）同步加严）。

不做：不接 Store/SQLite；不改任何状态文件读写/锁/线程/网络/controller；不改 API 路由/响应
形状/默认值/端口段；不改前端；不删旧代码/旧写路径（M5-1 才收）；不修长锁；不新增第三方依赖。

### 注入约定（domain 不碰的四件事）

时间 / 随机 / ID / 端口占用这几件一律由调用方注入，**传值或传 callable 都行，domain 不许自己取**：

| domain 函数 | 注入的东西 | 注入者 |
| --- | --- | --- |
| `entries.delay_state(..., when_text)` | 「这批测速是哪一刻的」那句后缀 | `Pool._delays_when_text(stamp)` |
| `entries.phase2_doc(..., eff, resolve_path, apply_node_chains, listeners, …)` | 最短路径、自动链式代理合成、凭据派生、listener 基线（**回调**，在 apply 之后才取）、节点级链式的重算结果 | `Pool`（`_ensure_path_proxy` / `resolve_path` / `_entry_password` / `_specify_users` / `_probe_listener` + `_local_listeners` / `_apply_node_chains`） |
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

既有测试的改动只有两类：**守卫的证据来源**（判据与文案一字未动）与**domain 禁用清单的加严**
（check-m1-2 指出的守卫缺口）。另有一批自证断言被换成独立金标/ref 差分（见下一节）。

| 测试 | 改什么 | 为什么必须改 |
| --- | --- | --- |
| `test_panel_js.TestGlobeWiring.test_backend_gives_geo` | 读的文件从 `mihomo_mgr.py` 改为 `mihomo_mgr.py` + `mihomo_pool/domain/views.py` 拼接 | 节点行的键（`"geo"`/`"geo_source"`）随 item 229 搬到 `domain/views.py:node_row`，原文件里不再有这两个字面量。断言内容（`"geo": geo`、`"geo_source": geo_source`、`def node_geo(`）与失败文案没变 |
| `test_composition_root.TestImportSideEffectGuards.test_import_server_and_package_in_clean_cwd_has_no_side_effects` | 期望模块数 `21` → `30` | 包内新增 9 个 domain 模块；这条断言要的是「包内每个模块在干净 cwd 里无副作用导入」，模块数只是确认探测跑过。判据（`ok: True`、无写盘、sentinel 不变）没动 |
| `test_architecture.TestFuturePackageArchitectureSkeleton.test_domain_has_no_io_env_or_direct_clock` | `FORBIDDEN_DOMAIN_IMPORTS` 增 `time`/`datetime`/`random`/`uuid`/`secrets`/`importlib`/`logging`/`platform`/`getpass`/`sys`；`FORBIDDEN_DOMAIN_CALLS` 增 42 个（`random.*`、`uuid.uuid4`、`secrets.token_hex`、`time.*_ns`、`datetime.datetime.now`、`importlib.import_module` 等） | check-m1-2 实测 `from time import time; time()` 与 `import random; random.random()` 在加严前**全绿**——这是防线缺口（当时 domain 实际干净）。断言方式（逐文件 AST 扫）与失败文案没动 |

`tests/run_all.py` 的 `modules` 列表追加 `test_domain_m1_2`（原 16 个一个没少，
`test_architecture` 里那条「原测试模块被删」的守卫照旧通过）；新增 `tests/diff_refs_m1_2.py`
（改前语义的独立参考实现，只在测试里 import）。

## 旧/新差分覆盖（`tests/test_domain_m1_2.py` 75 条 + `tests/diff_refs_m1_2.py`）

**上一版这里把「身份断言」写成了「差分」，check-m1-2 指出后已改正**（`mihomo_mgr` 把模块级
符号原样再导出，`assertEqual(m.foo(...), d_foo.foo(...))` 是同一对象调两次，不是差分）。
现在证据分三级，只有 ① 算差分：

| 级别 | 形式 | 能证明什么 |
| --- | --- | --- |
| ① 独立参考实现 / 金标 | `tests/diff_refs_m1_2.py` 按 `b594731` 逐字复刻（**不 import domain 任何函数**，只 `import mihomo_mgr` 取异常类），或手算金标 | 旧/新同一输入同一输出 |
| ② 身份断言 | `assertIs(m.foo, d_x.foo)`、异常类、`MappingProxyType` 表共享 | 是委托不是复制——**不计入差分** |
| ③ 行为冒烟 | 固定期望值 | 只证明「没坏到这个程度」 |

① 的输入矩阵（`Test*GoldenDifferential`，`tests/diff_refs_m1_2.py` 720 行）：

| 类 | 覆盖（ref 对照 domain） |
| --- | --- |
| `TestConfigGoldenDifferential` | `parse_port_range` 17 组 × 2 个 `default`（含 `~`/`–`/注释/重复/越界/4 位/缺值，异常类型 + 文案逐字）、`size_text` 15 个值 + 进位边界（`1024*1024-1` = `1.0 MB`）+ `None`/`"abc"` 同一异常；`backoff_delay` 7×4；`keywords_split`/`keywords_match` 4×5；`clean_country_bindings` 14 组 × 宽容/严格（含重复端口、越界、非整数、非 dict）；`state_file_consequence` 9 个文件名 + 兜底 |
| `TestGeoGoldenDifferential` | `haversine_km` 5 对（含同点、对跖点）；`name_region_hint` 10 个名字；`country_code` 7 名字 × 12 个 info（中文名/英文名/两位码/大小写/空白/无字段/非 dict）；`country_label` 7 个码 |
| `TestQualityGoldenDifferential` | `quality_tags` 18 组（`pc_type` 各值 + 多标签共存）；`node_availability` 10×3×2×2；`auto_test_counts` 5×3；`stable_index` 5×5 + 空池异常；`ipq_asn_kw`/`ipq_scored_parts`/`ipq_score`/`ipq_score_sources` 35 组 info（`company` 嵌套、中文机房词、四源齐全、风险边界、布尔 `risk_score`）；`ipq_record_sources` 9 / `ipq_info_geo_ts` 9 / `ipq_geo_complete` 11 / `ipq_risk_label` 10；`finite_ts_or_none` 金标 + `Pool._num_or_none` 委托 |
| `TestSourcesGoldenDifferential` | `content_meta` 3×3；`source_meta` 6 种 record × 3 种 mtime × 3 name（含 `ts_source` 三态与键顺序）；`source_meta_record` 11 组；`source_meta_view` 现算年龄；`source_schedule_view` 10 组（无效 cron 时 `next_run` None、非 str/布尔字段）；`source_row` 3 源 × 6 audit × 2 loaded × 2 disabled（`missing` 时 12 个计数全 None、超时不算测出、坏计数器同样抛）；`sources_totals` 8×3 |
| `TestViewsRowGoldenDifferential` | `node_row` 5 种 quality × 6 种延迟 × 2 停用 × 2 测过 × 3 种 chain_row（`"x"`/None 不漏给接口、`chain_path` 只在 kernel 来源时给）；`port_entry_row` 9 个场景（sticky 失效账号、chain 三态、specify、random 丢成员、item 缺席、未知 members） × 2 名单 × 2 runtime × 2 proxies × 5 probe，**含键顺序** |
| `TestPhase2DocGoldenDifferential` | 整份 doc 对 `ref.phase2_doc`：4 种 mode × 2 套 chain_states × 2 个 apply 回调；未知 mode；apply 时序（fresh states 覆盖传入） |
| 既有 `_ref_*`（保留） | `node_availability`/`auto_test_counts`/`delay_state`/`entry_password`/`specify_users`/`normalize_entry`/`entry_plan`/`zone_threshold`/`parse_zone_threshold`/`country_groups`/`country_totals`/`allocate_zone_port`/`zone_plan`/`chain_state`/`entry_members_state`/`entry_stale_users`/`delay_rank`/`node_row_key`/`merge_rows`/`dedupe_rows`（`TestEntriesDifferential`/`TestZonesDifferential`/`TestViewsDifferential`/`TestQualityDifferential`） |

**数据表也钉了金标**（`TestGoldenTables`）：`COUNTRY_CENTROID`/`COUNTRY_LABELS`/`COUNTRY_NAME_CODES`
= 80/80/97 条 + 6 国中文名 + 5 个英文名 + `HK=(22.3,114.2)`；`_IPQ_KW` 18 个词、`IPQ_SOURCES`
4 个、`IPQ_GEO_KEYS` 9 个、`CHAIN_STATE_LABELS` 3 个。ref 会读这些表，所以表被改也会红。

③ 只剩：`entry_skip_reasons`/`reasons_log` 形状、`default_settings()` 每次新 dict、`source_meta_view`
现算年龄、`members_state`/`ready_note` 文案方向、`chain_state` 全分支真值表（ref 对照的是
`_ref_chain_state`，属 ①）。

② 的清单：`TestDelegationIsThin`（21 个模块级符号 `is` domain 对象、5 个异常类身份、
常量共享、13 个 `Pool` 方法对 `_domain_*` 引用恰好一次的 AST 检查，附反例自证）。

## A / B 修复（check-m1-2 的两条硬 BLOCK）

| 项 | 旧（head `e6734dc`） | 修后 |
| --- | --- | --- |
| **A** `_phase2_doc` 的 chain 状态时机 | wrapper 先 `_chain_states()` 再传进 domain；domain 调 `apply_node_chains` 却**丢弃其返回值**，用 apply 之前的旧状态筛 `HUB-PROBE` 与 `_build_chain` 的路径判断。`reload()` 前 `node_chain_state` 被置 `None`，是常态。 | `domain.entries.phase2_doc` 在 `apply_node_chains(doc, names)` 之后用**它返回的 fresh states**；`_entry_plan` 的读取时机仍在 apply 之前（base 如此）。wrapper 不再预读状态。同时把 listener 基线改成回调，也在 apply 之后取（与原顺序逐句对齐）。 |
| **B** 未知 `mode` 的统计口径 | `phase2_builder(mode)` 为 `None` 时直接 `continue`，`made` 丢弃 → `port_entries=0`、`entry_groups={}`。 | `builder is None` 时 `made.append(item)` 再 `continue`（base `7690` 的 `made.append(item)` 在循环尾），`port_entries` 与 `entry_groups` 与旧实现一致，且仍不生成组/listener。 |

**A/B 先红后绿**（`TestPhase2DocWrapperRegression`，走 `Pool._phase2_doc` 而不是直接喂 domain）：

- 修复前（`e6734dc` 的等价行为）：`test_provider_target_is_dropped_from_probe_group_after_refresh`
  红 —— `HUB-PROBE` 实得 `['幽灵节点', 'hk-01', 'jp-01', 'DIRECT']`，应为 `['hk-01', 'jp-01', 'DIRECT']`；
  `test_stale_chain_state_is_recomputed_not_trusted` 红 —— 实得 `['jp-01', 'DIRECT']`，应为
  `['hk-01', 'jp-01', 'DIRECT']`；`test_unknown_mode_entry_keeps_the_old_counting` 红 ——
  `port_entries` 实得 `0`，应为 `1`。三条 `FAILED (failures=3)`。
- 修复后：三条全绿；`run_fast` 102/102。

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

### 变异矩阵（check-m1-2 要求的「新测试真的会红」）

做法：在源码副本上逐项注入变异 → 跑 `tests/run_fast.py`（`PYTHONDONTWRITEBYTECODE=1` 避免
`.pyc` 顶替变异前的源码）→ 记录红/绿与失败用例名 → 从备份恢复 → **再跑一次确认 102/102 绿**
（防止「恢复不干净」把后面的结论带偏）。13 项全部红，恢复后全部绿。

| 注入 | `run_fast` | 抓它的用例 |
| --- | --- | --- |
| `quality.ipq_score` 固定返回 `(0,"住宅")` | 100/101 红 | `test_ipq_parts_and_score_match_old_implementation` |
| `quality.quality_tags` 提前 `return []` | 99/101 红 | `test_quality_tags_matches_old_implementation` + `test_node_row_matches_old_implementation` |
| `config.clean_country_bindings` 严格乱抛 / 其余 `return {}` | 100/101 红 | `test_clean_country_bindings_matches_old_implementation` |
| `config.parse_port_range` 非法范围文案加一个 `!` | 100/101 红 | `test_parse_port_range_matches_old_implementation` |
| `quality.node_availability` `<=` → `<` | 99/101 红 | `TestQualityDifferential.test_availability_and_counts` + `test_node_availability_matches_old_implementation` |
| `views.delay_rank` 排序反转 | 99/101 红 | `TestViewsDifferential.test_delay_rank_and_row_key` + `test_merge_and_dedupe` |
| `entries.normalize_entry` `note` 截断 200→199 | 100/101 红 | `TestEntriesDifferential.test_normalize_entry_field_by_field` |
| 变异 **ref 自身**（`_ref_node_availability` `<=`→`<`） | 100/101 红 | `TestQualityDifferential.test_availability_and_counts`（证明 ref 不是装饰） |
| **A 回退**：domain 丢弃 `apply_node_chains` 的返回值 | 99/101 红 | `test_four_modes_full_doc_matches_old_implementation` + `test_provider_target_is_dropped_from_probe_group_after_refresh` |
| **B 回退**：未知 mode 静默丢弃 | 99/101 红 | `test_unknown_mode_counts_like_old_implementation` + `test_unknown_mode_entry_keeps_the_old_counting` |
| 守卫：`from time import time; time()` | 99/101 红 | `test_domain_modules_are_clean` + `test_architecture::test_domain_has_no_io_env_or_direct_clock` |
| 守卫：`import random; random.random()` | 99/101 红 | 同上两条 |
| 守卫：`importlib.import_module("os")` | 99/101 红 | 同上两条 |

## 门禁实测（改后，本 worktree 现跑）

| 门禁 | 改前 | 改后 |
| --- | --- | --- |
| `tests/run_all.py` | 1007/1007 passed，0 skipped，82.5s | **1082/1082 passed，0 skipped，83.0s** |
| `node tools/ui-audit.mjs` | 52 pass / 0 warn / 0 fail | 52 pass / 0 warn / 0 fail |
| `node tools/contrast-check.mjs` | 42/42 过 4.5:1 | 42/42 过 4.5:1 |
| `node tools/panel-nodes-smoke.mjs` | OK | OK（testAll / runNodeTest / release / conflict） |
| `tests/run_fast.py`（新增） | — | **102/102 passed，1.29s**（≤3s 目标） |
| `tests/test_architecture.py` | 18/18 | 18/18（含 9 个新模块的规模/依赖/无 IO） |
| 四类边界（回归确认） | — | `TestCountryZones` / `TestIpqHealth` / `TestMultiSource` / `TestCronExpression` / `TestHistoryGrowth` / `TestSourceMetaTellsWhenItCameIn` / `TestSourceScheduleAndScheduler` / `TestSourceConsistency` 共 **128 条 OK** |
| `tests/test_domain_m1_2.py` | — | **75 条**（独立金标/ref 差分 7 类 33 条 + wrapper 级回归 3 条 + 既有差分/红线/委托 39 条） |

`run_all` 的增量：删掉 16 条自证断言（同一对象调两次，`m.foo` 与 `d.foo` 是同一函数），
新增 33 条独立金标/ref 差分 + 3 条 wrapper 级回归 + 1 条委托检测器自证，净 +21。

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
238  1472  mihomo_mgr.py
  1     1  tests/run_all.py
 45     0  tests/test_architecture.py
  4     1  tests/test_composition_root.py
  6     1  tests/test_panel_js.py
```

（`mihomo_mgr.py` 净 −1234 行：9800 → 8566。）

新增文件：`mihomo_pool/domain/{errors,config,geo,quality,entries,zones,listeners,sources,views}.py`、
`tests/test_domain_m1_2.py`、`tests/diff_refs_m1_2.py`、`tests/run_fast.py`、`docs/plan/m1-2-domain.md`。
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
- [x] 修复轮（check-m1-2）：A（`phase2_doc` 取 fresh chain states + listener 时序）、
      B（未知 mode 保留 `made`）、独立金标/ref 差分替换自证断言、守卫补 `time`/`random`/
      `importlib` 等、`Pool._num_or_none` 委托 `finite_ts_or_none`、变异矩阵 13 项
- [x] 门禁全绿 + 文档同步（`run_all` 1082、`run_fast` 102）
