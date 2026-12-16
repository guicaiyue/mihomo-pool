# ADR 0001：状态权威与内容文件例外（方案 A）

- 状态：已采纳（RFC v2.1，2026-12-16；M0-1 落文档）
- 关联：[`docs/ARCHITECTURE.md`](../ARCHITECTURE.md)、[`docs/STATE_MIGRATION_MATRIX.md`](../STATE_MIGRATION_MATRIX.md)

## 背景

当前可变控制状态分散在 `runtime/` 与 `configs/` 下的多个 JSON / 文本文件（settings、local、
secret、source_meta、port_entries、disabled_nodes、last_delays、ipq、sources.json）、
`configs/history/` 与派生产物（`source.yaml`、`runtime/config.yaml`、`configs/local-node.yaml`）。
多文件写入无法原子跨表，损坏/半写与“第一次运行”难以区分，且没有统一审计/决策/画像位置。
RFC v2 评估了两种方案：

- **方案 A**：SQLite 作为可变控制状态唯一权威；来源原文、历史、只读输入保留为文件权威。
- **方案 B**：来源原文/历史也入 SQLite blob。

## 决定

采用**方案 A**：

1. **SQLite**（stdlib `sqlite3`，目标 `runtime/state.sqlite3`）拥有**可变控制状态、索引、
   元数据、审计/决策、画像**：settings、port_entries、node_overrides/disabled_nodes、
   last_delays 与 probe_samples、ipq 三缓存、local_identity/cf_base、secrets、sources 索引、
   merged_source/source_meta、events、decisions、node_health、entry_policy_state、
   schema_migrations/meta 等。
2. **内容/只读输入权威文件例外**（不迁 DB blob，DB 最多存索引/元数据/指纹/解析节点目录）：
   - `configs/sources/*.yaml`：导入/上传的订阅原文，保留以便离线重启与回滚；不是 SQLite
     派生物。文件缺失/被外部修改时保留行并报读不到，不静默清空或删行；hash 变化走显式
     refresh/reindex 并记事件，不做静默恢复。
   - `configs/history/*` 与 `configs/history/.prune-state.json`：**`.prune-state.json` 与历史
     文件同目录保留文件为唯一权威**（原子写）；DB 只可选记索引，**不双写**；若要迁入 DB
     须能导出并明确旧镜像回读语义；不假设能从 DB 重建历史。
   - `configs/ports.conf`：只读输入；优先级 **文件 > `MPOOL_PORT_RANGE` > 默认 `20000-20999`**；
     生产 NAS 为 `22000-22999`；不迁 DB、不改优先级。
3. **原子派生产物**（app/effect 以 tmp + fsync + `os.replace` 生成，失败不污染上一份）：
   `configs/source.yaml`（合并结果，`reload()` 唯一读取入口）、`runtime/config.yaml`（mihomo
   运行配置）、`configs/local-node.yaml`（仅此一份，无 `runtime/local-node.yaml` 副本）。
4. **不迁移的遗留/运行期文件**：
   - `runtime/port_assignments.json`（32 项，代码已无引用）：不迁移、保留不动、文档标注；
     删除需单独审批；
   - `runtime/cache.db`（mihomo BoltDB，新库命名 `state.sqlite3` 避开）、geo 库、
     `sing-box-config.json`、`mihomo.log`/`service.log`/`subconverter.log` 等日志：留在 `runtime`，
     不迁 DB；
   - 旧并发/损坏痕迹（`.portpool-claims/`、`.run-all-import.lock`、`*.tmp`、`*.broken-*`）：
     过渡/证据，保留既有“不丢证据”原则。

## 完整边界与特殊规则

逐文件现状语义/目标存储/导出/测试见 [`docs/STATE_MIGRATION_MATRIX.md`](../STATE_MIGRATION_MATRIX.md)，
其中必须保持的语义包括：

- **`runtime/local.json`**：身份 `uuid`/`path` 与学习值 `cf_base` 在 DB 分开存（`local_identity`
  或 secrets + meta/settings；`cf_base` 由 `_learn()` 在**鉴权前**从 Host 解析写入，v1 保持现有
  “鉴权前观察、内存 last-known”时序，只把落盘改为合并后的短命令/outbox，不阻塞写锁、不因未鉴权
  请求频繁写）。身份丢失会让客户端已粘贴地址失效：DB 损坏/半写不得静默重建 uuid/path，
  保留证据并 fail-closed；导出恢复旧六键（`uuid,path,mixed_port,vless_port,cfws_port,cf_base`），
  三端口每次由构造参数/env 覆盖。
- **`runtime/secret`**：32 字符控制口 secret，**非 JSON**；缺失/空生成 md5，0644 现状、目标 0600；
  原值保留、导出必须原子写非 JSON 文件、不得轮换/重建；回滚旧镜像必须拿到同一 secret。
- **`runtime/source_meta.json`**：`{name, imported_ts, imported_at}`；缺失按 `source.yaml` mtime
  推断；`ts_source` 三态 `record/file/null`，不写 0；导出不得把 mtime 改成导出时刻。
- **`runtime/last_delays.json`**：`{node: int(ms) | "x"}`，无时间戳，批次时间取**文件 mtime**；
  `"x"` = 测过无值，不是 0/NULL；导出时若延迟未变化不重写文件或用 `os.utime` 固定 mtime 为测量
  时间，避免旧镜像把旧结果当刚测。
- **`runtime/ipq.json`**：三顶层 `nodes`（节点画像 16 字段）、`ips`、`node_ip`；TTL
  `NODE_IP_TTL=6h`、`IPQ_TTL=48h`；目标落为 `node_health.ipq_json` + `ip_cache(ip, data_json,
  updated_at)` + `node_ip(node_name, ip, ts)`（或等价完整 ipq 缓存表）；导出重建三键，不能丢
  `ips`/`node_ip` 与 TTL；`ipq_health` 为进程态保持并说明；IPQ 关闭/无数据不算失败。
- **国家分区跨表**：`settings.country_bindings` 与自动条目 `port_entries.auto_country` 的保存/
  同步/apply 失败回滚同一用例；保持“自动条目只有同步维护、手写 409、无节点删条目释放绑定/端口”
  的既有契约；`country_zones` 默认仍为 0。
- **`runtime/legacy-export-manifest.json`**：过渡期写穿导出的旧文件清单/哈希/大小/导出时间，
  **manifest 自身不计入 hash 列表，但纳入备份和文件清单**；导出最后落盘（见 ADR 0004）。
- **`runtime/port_entries.json`** 旧 API 条目键集合保持不变（新增键只在有新语义时出现或走契约
  版本）；`created_at/updated_at` 迁移可空/回填 mtime 并注明“非真实历史”。
- **`configs/sources.json`**：来源 id 稳定、`sha256_short=sha256[:16]` 派生但输出一致、
  `imported_at` 原字符串保留。

## 后果

- 任何状态修改先写 DB 事务；过渡期通过唯一 `legacy_export.py` 写穿旧文件，导出失败留 dirty/outbox
  并在 `state_write`/回执显示。生产不双写两套权威，双跑只用于测试差分；旧 JSON 后端仅作测试对照/
  迁移工具，**不作为生产回退开关**（生产回滚走旧镜像 `MPOOL_TAG`）。
- 停写/退场 legacy_export、清理旧文件、删除旧路径/旧数据各自需单独审批；默认写穿至少保留一个
  稳定观察周期（见 [`docs/APPROVAL_MATRIX.md`](../APPROVAL_MATRIX.md)）。
- 若改为方案 B（来源原文/历史入 DB blob）须主人批准；本 ADR 记录当前已确认选择为方案 A。
