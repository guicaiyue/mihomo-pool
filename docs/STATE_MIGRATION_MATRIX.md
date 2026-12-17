# mihomo-pool 状态/文件权威与迁移矩阵（RFC v2.1）

> M0-1 文档基线，基线 `master` `28b9c07`。本轮只描述目标与现状，不改运行代码。
> 权威决策见 [ADR 0001](adr/0001-state-authority.md) 与 [ADR 0004](adr/0004-migration-rollback.md)；
> 当前文件路径/读写点以仓库代码为准（`mihomo_mgr.py`、`server.py`、`deploy/`、`README.md`）。
> 表中“测试”列指目标 M2 迁移/契约测试与既有回归的覆盖方向；M0-1 不新增行为测试。

## 1. 完整文件/来源 → 权威 → 目标存储/导出矩阵

| 文件/来源 | 现状与语义（`28b9c07`） | 权威归属 | 目标存储 / 导出方式 | 关键约束 / 测试 |
| --- | --- | --- | --- | --- |
| `runtime/settings.json` | `DEFAULT_SETTINGS` 12 键：`max_ms,keywords,test_url,ttl_s,node_name,auto_test_s,test_parallel,ipq_enabled,ipq_ipapi_key,country_zones,country_threshold_ms,country_bindings`（item 221 新增 `test_parallel`，默认 8、范围 1-64，旧文件缺键按默认）；只读已知键，只存覆盖值；`country_bindings` 经 `clean_country_bindings`（读宽容/写严格）；`country_zones` 默认 0 | **SQLite** | `settings(key, value_json, updated_at)`；导出旧 JSON 仅覆盖键（保持只读已知键/整体替换语义） | `country_bindings` 与 `port_entries.auto_country` 的保存/同步/apply 失败回滚同一用例；`ipq_ipapi_key` 目前在 `GET /api/v1/settings` 与 `status.settings` 原文返回——v1 保持原契约，不擅自脱敏/迁移 secrets（脱敏属契约变更需主人批准）；不写日志；读坏文件挪 `.broken-<ts>` + `state_errors` 语义保留 |
| `runtime/local.json` | `{uuid,path,mixed_port,vless_port,cfws_port,cf_base}`；只信任并保留 `uuid/path/cf_base`，三端口每次由构造参数/env 覆盖；`cf_base` 由 `Handler._learn()` 在**鉴权前**从 Host 解析写入（`learnable` 仅匹配 `<port>-<label>.<base>` 形态）；现状 0644 | **SQLite**（身份与学习值分开） | `local_identity`（uuid/path）或 secrets + `meta/settings`（`cf_base`）；导出恢复旧六键（三端口用当前构造参数/env 覆盖） | 身份丢失会让已粘贴客户端地址失效：DB 损坏/半写不得静默重建 uuid/path，保留证据并 fail-closed（旧坏文件挪走逻辑见 §4）；**v1 保持现有“鉴权前观察、内存 last-known”时序**，只把落盘改为合并后的短命令/outbox，不阻塞写锁、不因未鉴权请求频繁写；若要改到鉴权后更新须单列并请主人批准；测试 `_learn` 时序/安全边界与 `local.json` 半写证据；导出文件权限目标 0600 |
| `runtime/secret` | 32 字符控制口 secret，**非 JSON**；缺失/空生成 md5，现状 0644；`_load_secret` 文件在但空时留 `.broken` 证据并生成新值 | **SQLite**（`secrets`） | 导出必须原子写**非 JSON** `runtime/secret`（tmp+fsync+replace）；迁移读旧文件原样 | 回滚旧镜像必须拿到同一 secret；不得轮换/重建；空/损坏规则沿用；权限 0600；缺失/空/权限/非 JSON 导出回归测试 |
| `runtime/source_meta.json` | 可能存在/缺失；`{name, imported_ts, imported_at}`；缺失按 `source.yaml` mtime 推断；`ts_source` = `record`/`file`/`null`，不写 0；组合来源名为“合并 N 个来源”等；当前本机文件可缺失，测试迁移缺失与存在两种 | **SQLite** | `meta`/`merged_source` 行；导出恢复完整 JSON，且不能把 mtime 改成导出时刻 | `ts_source` 三态保留；`imported_at` 原字符串保留；导出后旧镜像读到的“导入于”语义不变；测试缺失/存在/坏文件/导出不改语义 |
| `runtime/port_entries.json` | `{entries:[{port,name,mode,members,users,via,note,enabled[,auto_country]}]}`；`_normalize_entry` 容错/去重/排序/mode 白名单（`random|sticky|specify|chain`）/`auto_country` 只认已知国家码；端口越界/占用校验；保存/apply 失败恢复 | **SQLite** | `port_entries`（原字段 + `users_json`，或等价映射）；`policy_json` 新增可空；`created_at`/`updated_at` 迁移回填 null 或 mtime 并注明“非真实历史” | 旧 API 条目键集合保持不变（新增键只在有新语义时出现或走契约版本）；自动条目只有同步维护、手写 409、无节点删条目释放绑定/端口等既有契约不弱化；保存/apply 失败恢复旧 entries 再保存；端口占用检查（新建/停用→启用）保留 |
| `runtime/disabled_nodes.json` | 节点名 JSON 数组，与来源是否仍存在无关；`_load_disabled`/`_save_disabled`；读坏留证据 | **SQLite** | `node_overrides`（节点名 PK、`disabled`、`reason`、`updated_at`）或等价 `disabled_nodes` 集合；导出回数组 | 节点暂不在名单时禁用记录仍保留；批量启停+reload 回执兼容；至少保留一个节点的既有校验不弱化；坏文件证据 |
| `runtime/node_chains.json` | 节点级链式（item 207）：`{"chains":{"<目标>":{"via":"<中转>","updated_ts":<ts>}}}`；目标←中转，支持最多 4 跳；`_load_node_chains`/`_save_node_chains`；缺失/旧裸映射宽容、坏 JSON 挪 `.broken-<ts>` + `state_errors`；写盘失败记 `state_write` 并回滚内存；测速结果只在进程内存不写本文件 | **SQLite**（目标表扩展时随 `node_overrides` 或单独 `node_chains(target PK, via, updated_ts)`） | 导出回同一 JSON；缺失按无配置；写入原子（tmp+fsync+replace）；不混 `port_entries` 的 `members`/`via`，不混 `chains/probe` 临时状态 | 自串/循环/超 4 跳/不存在/禁用/provider 拒绝；写盘/reload 失败回滚；禁用节点配置保留为显式无效、删除目标剪枝并落盘；重启/重载保留；配置生成注入 `dialer-proxy` 使端口条目与 `GROUP_PROBE` 按链式出站；链式测速路径必须从内核 `/proxies` 读回（`path_source=kernel`）；旧字段/旧快照不弱化 |
| `runtime/last_delays.json` | `{node: int(ms) \| "x"}`；无时间戳，批次时间取**文件 mtime**（`last_delays_ts`）；`"x"` = 测过无值，不是 0/NULL；保存失败不抛、记录 | **SQLite** | `node_health` + `probe_samples`（`delays_ts`/批次时间、`"x"` 语义保留） | **导出时若延迟未变化不重写文件或用 `os.utime` 固定 mtime 为测量时间**，避免旧镜像把旧结果当刚测；`"x"`/陈旧/无时间戳（None 不写 0）回归用例；保存失败不使主操作失败 |
| `runtime/ipq.json` | 三顶层：`nodes`（节点画像，纯度记录含 `score_parts`/`sources`；item 206 起纯度关闭时也可有只含 `ip/country/city/lat/lon/isp/as/ts/ip_ts/info_ts` 的地理记录，`score:null,score_parts:0,sources:[]`）、`ips`（IP 情报缓存；旧记录只有 `ts`，地理专用查询记 `geo_ts`）、`node_ip`（节点→IP+ts）；TTL `NODE_IP_TTL=6h`、`IPQ_TTL=48h`；不新增文件名 | **SQLite** | `node_health.ipq_json` + `ip_cache(ip, data_json, updated_at)` + `node_ip(node_name, ip, ts)`（或等价的完整 ipq_cache 表）；导出重建三键 | 不能丢 `ips`/`node_ip` 与 TTL；`ipq_health` 为进程态保持并说明（item 206 追加修复的逐节点探测失败 `geo.node_failures` 也只在该进程态里，不落入本文件三键）；纯度关闭只停止四源评分、出口 IP/地理仍更新，不把关闭/无数据当失败；旧记录 `info_ts` 缺失回退 `ts`/中性 60 语义保留，旧 `ips` 缺 `geo_ts` 回退 `ts`，旧记录缺经纬度不当作地理缓存命中；测试 TTL/过期/缺数据/三键导出/旧格式兼容 |
| `configs/sources.json` | 列表；字段 `id,name,url?,enabled,order,sha256,sha256_short,size,imported_at,nodes`（`sha256_short=sha256[:16]` 派生但输出一致；`imported_at` 字符串）；item 209 起每条还带 `cron`（5 段表达式或 `""`）、`next_run`（epoch 或 `null`）、`last_attempt`、`last_run`、`last_status`（`never/running/ok/failed`）、`last_error`、`last_diff`（新增/删除/未变计数 + 分析摘要；从未成功为 `null`）；缺字段旧记录宽容读成未设置/未运行，不编时间/0；`*_at` 为视图派生字符串 | **SQLite** | `sources` 表保留字段语义（id/name/kind/location/url/enabled/order/sha256/sha256_short/size/imported_at/nodes_count/last_refresh_*/last_error/doc_path）；item 209 字段映射到来源表（`cron,next_run,last_attempt,last_run,last_status,last_error,last_diff_json`），`*_at` 视图派生；`sha256_short` 派生但输出一致；`imported_at` 原字符串保留 | 来源 id 稳定；URL/文件导入差异；API `/sources` 字段逐项快照（每行含 `cron,next_run,next_run_at,last_attempt,last_attempt_at,last_run,last_run_at,last_status,last_error,last_diff`，顶层 `timezone`）；来源行/刷新/删除/重复导入/旧单 source 迁移差分测试；重启按 cron 重算 `next_run` 且错过窗口不补跑；失败保留旧内容并推进 `next_run`；`sources.json` 写盘失败 `saved:false`/`write` 兼容且 `state_write` 后果句沿用“只在内存里生效：重启后会退回上一份”；旧格式缺字段宽容 |
| `configs/sources/*.yaml` | 本地导入/上传的订阅原文（无 URL 可重取，含 proxy-groups/rules/rule-providers/proxy-providers）；`_source_file` 按 id 安全化命名 | **内容权威文件（保留，不迁 DB blob）** | 文件系统；DB 只存索引/元数据/指纹与解析节点目录（`doc_path` 指向文件） | **不是 SQLite 派生物**（方案 A，不选 blob 方案 B）；保留以便离线重启/回滚；文件缺失/被外部修改时保留行并报读不到，不静默清空或删行；hash 变化走显式 refresh/reindex 并记事件，不做静默恢复；重新导入/重写 `source.yaml` 后 reload 测试 |
| `configs/history/*`、`configs/history/.prune-state.json` | 历史恢复直接读盘；`.prune-state.json` 存上次清理元数据（`ts/pruned/pruned_bytes/failed/reason`）；文件名 `YYYYmmdd-HHMMSS-<safe>[-seq]`；默认上限 50 份/不限字节；写失败不使导入失败，清理失败不影响导入 | **内容权威文件**（SQLite 可记索引） | **`.prune-state.json` 与历史文件同目录保留文件为唯一权威**（原子写）；DB 只可选记索引，不双写；若要迁入 DB 须导出并明确旧镜像回读语义；不假设能从 DB 重建历史 | 历史写失败不使导入失败（`written:false`/`write_error`/`reason` 语义保留）；清理失败不影响导入；清理并发锁测试；`_prune` 绝不删刚写的一份；`.prune-state.json` 不随 DB 重建 |
| `configs/ports.conf` | 只读输入；优先级 **文件 > `MPOOL_PORT_RANGE` > 默认 `20000-20999`**；生产 NAS `22000-22999`；`parse_port_range` 坏行报错 | **只读输入文件** | 保持原样读取，不迁 DB、不改优先级 | `parse_port_range` 坏行报错；`status.port_range.source` 三值 `file/env/default` 保留；生产端口不动（danger，见审批矩阵）；`file` 存在但未写 range 时 `source=default` 语义保留 |
| `configs/source.yaml` | 合并结果，`reload()` 直接读它作为唯一入口；由 `Pool.rebuild_source` 合并来源后写出 | **派生产物** | 由 app/effect 原子写（tmp+fsync+replace），成功后才 reload；失败不污染上一份 | 导出失败进 `state_write`/回执；DB 说已改但文件旧不允许静默存在；重载失败保留上一份可跑配置；现有 mihomo 加载测试 |
| `runtime/config.yaml` | mihomo 运行配置；`reload()` 生成/写入并 `POST /configs`；内核在读的那份；`_dump` 先序列化再一次性替换 | **派生产物** | 由 app/effect 原子生成（tmp+fsync+replace） | danger：不改生产值；生成逻辑契约测试 + 现有 mihomo 加载测试；禁止手改（仓库红线） |
| `configs/local-node.yaml` | 目前 `server.py::save_local_node_file` 非原子直接 `open(...,"w")`，启动线程调用；一个能连上的节点都没有时不写；**仓库当前没有 `runtime/local-node.yaml`**（M2 不新增 runtime 副本，除非明确变更） | **派生产物** | 改由 app/runtime 原子生成（tmp+fsync+replace） | 可重建；原子写测试；不改鉴权/客户端契约；不生成失败时保留上一份或被说明；下载/存盘同源（同一 `text`）语义保留 |
| `runtime/port_assignments.json` | 32 项，代码已无引用（遗留文件） | **遗留文件** | 不迁移、保留不动、文档标注 | 不删除；删除需单独审批；迁移不得把它当活跃状态 |
| `runtime/legacy-export-manifest.json` | 现状不存在；M2-1/M2-6 过渡写穿导出的 manifest | **派生产物/过渡一致性文件**（随导出最后落盘） | 记录各旧文件 hash/大小/导出时间、`export_generation`/导出时间；**manifest 自身不计入 hash 列表，但纳入备份和文件清单** | manifest 最后落盘；崩溃点/缺失/多出/被删/回滚再升级测试；与 `export_pending`/outbox 配合（见 §4） |
| `runtime/state.sqlite3`（+ `-wal`/`-shm`）、`runtime/state.lock`、`runtime/state.sqlite3.broken-*` | M2-1 起的 SQLite 权威库（0600、WAL、`busy_timeout`）、跨进程启动/迁移互斥锁文件（flock，0600，不删除以免 inode 竞争）、以及损坏库的隔离证据 | **SQLite 权威 / 运行痕迹** | 库不导出、不备份为旧格式；`.broken-<ts>` 证据保留不覆盖，由启动判据**读取** | 损坏/0 字节/半写/坏 `schema_migrations` 结构：第一次启动隔离+拒绝，**第二次启动仍 fail-closed**（不重导、不空初始化、不重建 identity/secret），唯一显式恢复入口 `restore_database` 把证据归档到 `runtime/legacy-state-backup/broken-db-<ts>/`；`state.lock` 用 flock 互斥（同线程可重入、跨进程等待超时 `StoreBusyError`），并发启动只有一个进程迁移/导出 |
| `runtime/cache.db`、geo 库（`geoip.metadb`/`geosite.dat`）、`sing-box-config.json`、`sing-box.log`、`mihomo.log`、`service.log`、`subconverter.log` | 运行生成/缓存/日志/内核 BoltDB；`cache.db` 是 mihomo BoltDB；日志有轮转约定（`mihomo.log` 8MiB -> 保留尾部 1MiB 到 `.1`） | **非面板状态** | 留在 `runtime`，不迁 DB；新库命名 `runtime/state.sqlite3` 避开 `cache.db`；geo 不碰 | 日志轮转/容量契约保留；不把运行缓存当面板状态迁移；迁移不得覆盖/清理这些文件 |
| 旧并发/损坏痕迹（`.portpool-claims/`、`.run-all-import.lock`、`*.tmp`、`*.broken-*`） | 并发/损坏处理痕迹；`.portpool-claims/` 测试端口段锁；`.run-all-import.lock` 旧测试 import 串行（M1-1 去 import 副作用后不再生成）；`*.broken-<ts>` 坏状态证据 | **过渡/证据** | 单写者后不再需要；损坏/迁移失败用备份目录 + 事件显式记录 | 保留既有“不丢证据”原则；测试目录锁/坏文件挪走语义；M5 收口后再决定是否退场（需审批） |

**内容/状态权威总结**：SQLite 拥有**可变控制状态、索引、元数据、审计/决策、画像**；
`configs/sources/*.yaml`、`configs/history/*`（含 `.prune-state.json`）、`configs/ports.conf` 是
**内容/输入权威文件**；`configs/source.yaml`、`runtime/config.yaml`、`configs/local-node.yaml`
是**原子派生产物**。此边界写入 `docs/ARCHITECTURE.md` 与 ADR，并有测试守卫。

## 2. 迁移输入形状（M2-1 穷举）

迁移读取旧状态必须逐项容错并留证据，覆盖：

- **空/缺失**：目录里没有旧文件 -> 按“无旧状态”初始化新 DB（启动决策情形 1）；只有 `source.yaml`
  时按既有旧单来源收编逻辑处理（`_ensure_sources_migrated` 语义）。
- **缺键**：`settings.json` 只有部分覆盖键 -> 其余回 `DEFAULT_SETTINGS`；`local.json` 缺 `cf_base`
  按空串；`source_meta.json` 缺字段 -> 按 mtime/默认名推断（`ts_source=file`）。
- **旧 wrapper/兼容形状**：`port_entries.json` 允许 `{entries:[...]}` 或裸数组；重复端口去重、
  非法条目丢弃（`_normalize_entry` 语义）；`disabled_nodes.json` 非数组按空处理但报坏状态。
- **半写/0 字节/纯文本坏（如 secret 非 JSON、`*.tmp` 残留）**：读不出来 -> 挪
  `<name>.broken-<ts>`（不覆盖原证据）+ `state_errors`/`state_history` 等价信息；`secret` 非 JSON
  是正常格式（纯 32 字符），空/缺失按既有规则生成并记录；**身份/secret 缺失不得静默当新装覆盖证据**。
- **未知 schema**：manifest/`schema_migrations` 记录版本高于当前支持 -> fail-closed 拒绝启动
  （不降级、不覆盖），保留证据，`/health` 失败。
- **损坏/半写 DB**：备份 `.broken-<ts>`，fail-closed 等人工；不自动重新生成 uuid/path/secret。
- **旧 `last_delays.json`**：值只接受 int 或 `"x"`；其它类型按既有宽容语义处理并有测试；mtime 缺失
  （`os.path.getmtime` 失败）-> `last_delays_ts=None`（不写 0）。
- **旧 `ipq.json`**：三键缺失任一按空缓存；`nodes` 中旧记录无 `score_parts`/`sources` 按
  `ipq_record_sources` 补标注（没有 `score` 的新地理记录已有 `score_parts:0,sources:[]`，
  不补成 1/4 源）；`ips`/`node_ip` 原样保留；旧 `ips` 无 `geo_ts` 时地理新鲜度回退 `ts`，
  只有 country/city、`lat/lon=null` 的旧情报不算地理缓存命中，下一轮补查。
- **旧 `sources.json`**：缺 `url`/额外键宽容；索引存在但某 `configs/sources/<id>.yaml` 缺失 ->
  保留行并报读不到；hash 变化走显式 refresh/reindex（不静默恢复）。
- **迁移失败**：单事务回滚 + 保留备份/证据 + fail-closed，不以空状态启动。

## 3. 导出 round-trip（旧文件 -> 迁移 -> 操作 -> 导出 -> 旧镜像读入 -> 再升级检测）

M2-1/M2-6 必须用 sanitize 旧状态 fixture + 临时根目录做完整 round-trip，验收：

- `secret`：导出为**非 JSON**、原子写、内容与原值逐字节一致；不得轮换；
- `local.json`：导出恢复六个旧键，`uuid/path/cf_base` 与迁移前一致，三端口取当前配置；
- `source_meta.json`：导出完整 JSON，`imported_ts/imported_at` 不被改成导出时刻；缺失场景可按
  `source.yaml` mtime 重现 `ts_source=file`；
- `last_delays.json`：导出 `{node: int|"x"}`；延迟未变化时**不重写文件或 `utime` 固定 mtime 为
  测量时间**；`"x"` 语义不丢；
- `ipq.json`：三顶层 `nodes`/`ips`/`node_ip` 完整重建，TTL 语义与 `info_ts` 保留；
- `sources.json` / `sources/*.yaml` / `history` + `.prune-state.json`：文件保留、索引字段快照一致、
  `.prune-state.json` 为唯一权威且不被 DB 覆盖；
- 旧镜像读回导出的旧文件后行为一致（可加载配置、可读条目/设置/身份/secret）；再次启动不误判为
  回滚（正常导出后再启动不误判）。

## 4. 回滚后再升级判定与导出崩溃一致性

见 [ADR 0004](adr/0004-migration-rollback.md)，矩阵层面的判定规则：

1. **启动先看 pending/outbox**：若 `export_pending`/待办存在，先从 DB 重试导出直到完成；此时**不**
   进入“回滚期间旧镜像写过”的重导入路径。
2. 只有 `export_pending=0` 且 manifest 完整时，旧文件 hash 与 manifest 不一致才视为回滚期间旧镜像
   写过：备份当前 DB -> 按既定回滚后再升级策略处理（见 ADR 0004；随 M2-6 迁移/回滚方案演练并经
   Monorepo 专家独立核验）；**推荐默认**：以旧 JSON 为准重新导入并写事件；任何解码/校验失败
   fail-closed 立即报。
3. **导出顺序**：逐个旧文件 tmp+fsync+`os.replace`，**最后**落盘
   `runtime/legacy-export-manifest.json`；DB 命令提交记录 `export_generation`/`export_pending`，
   导出成功后确认 generation 并清 pending。
4. **旧文件缺失/多出/被删**：缺失或无法读取 -> 保留 DB 状态并按 pending/诊断上报（不静默删行/
   清空）；多出文件 -> 记诊断不自动删除；已删除且 manifest 有记录的旧文件按缺失处理。
5. **崩溃点测试**：每个旧文件写完但 manifest 未写；manifest 写前/写后；正常导出后再启动不误判；
   pending 时重启重试导出；旧文件缺失/多出/被删。

## 5. 特殊语义与保留默认

- **`last_delays` mtime / `"x"`**：文件本身无时间戳，mtime 即批次测量时间；`"x"` 表示“测过但无
  可用数值”，不是 0/NULL；导出保持不重写/固定 mtime，读取时缺失时间给 `None`（不编 0）。
- **`secret` 非 JSON**：文件只存 32 字符纯文本；导出/原子写保持非 JSON；旧镜像回滚必须拿到同一值；
  权限 0600；禁止轮换/重建（审批矩阵第 3 项）。
- **`ipq` 三键/TTL**：`nodes` / `ips` / `node_ip`；`NODE_IP_TTL=6h`、`IPQ_TTL=48h`；关闭
  纯度（`ipq_enabled=0`）或无数据视为未知/不判失败，且仅停止四源纯度评分，节点出口 IP/
  地理子路径仍运行并落同一份三键文件；`ipq_health` 进程态不迁 DB（新增 `geo` 子视图同在进程态）。
- **`probe_samples` 保留默认**：每节点最近 **200 条**且最近 **7 天**；总行数上限 **500,000**；
  低优先级清理任务与上限测试；上限可调 settings，默认值见
  [`docs/INTELLIGENCE_DEFAULTS.md`](INTELLIGENCE_DEFAULTS.md)。
- **保留期**：`events` 默认 14 天或 10k 行；`decisions` 默认 30 天或 5k 行；低优先级清理任务 +
  上限测试。
- **审计/画像脱敏**：订阅 URL token、`ipq_ipapi_key`、`secret`、`cf_base`、controller 地址、Host
  不得入库/日志；v1 API 的 `settings.ipq_ipapi_key` 原文返回契约不变（脱敏属需批准的契约变更）。

## 6. 危险区与审批提示

按主人授权（msg_671dde7a8469）：全部阶段完成、门禁/契约/场景验收绿、备份与临时根/复刻目录
round-trip 演练通过、并经 Monorepo 专家独立核验通过后，直接推进 M2-6 cutover 与最终 release，
不再逐节点等主人审批；M2-6 仍须完成备份/演练/迁移回滚验证（失败 fail-closed 立即报），发布前
release 计划与最终证据发 Monorepo 专家确认。`legacy_export` 保留写穿至少一个稳定观察周期、不删
旧状态数据文件；停写/退场/删旧数据仍需另行审批；danger 区不动。开发轮不碰 NAS/生产，
`runtime/`、`configs/`、`bin/`、`.env` 不进提交。
