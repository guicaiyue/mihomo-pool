# ADR 0004：迁移/回滚协议与导出 manifest 崩溃一致性

- 状态：已采纳（RFC v2.1，2026-12-16；M0-1 落文档；M0-2 补丁同步授权口径 2026-12-17）
- 关联：[`docs/STATE_MIGRATION_MATRIX.md`](../STATE_MIGRATION_MATRIX.md)、[`docs/APPROVAL_MATRIX.md`](../APPROVAL_MATRIX.md)

## 背景

M2-6 将把默认后端切到 SQLite；旧镜像（回滚 `MPOOL_TAG`）仍会读写旧 JSON 文件。必须保证：
旧状态一次性完整导入、读写崩溃不产生半截/静默丢身份、回滚期间旧镜像写入后再次升级有确定判定。

## 决定

### 1. 启动决策流程（六种情形，均需测试）

1. **无 DB、无旧状态**：初始化新 DB，不迁移；记录事件。
2. **无 DB、有旧状态**：先原子备份旧状态到 `runtime/legacy-state-backup/<timestamp>/`（0600）；
   单事务导入全部旧文件；校验计数/关键字段/身份/`secret`/时间戳；写
   `runtime/legacy-export-manifest.json`；失败 -> fail-closed 报错并保留备份/证据，不以空状态启动。
3. **有 DB、同 schema**：正常启动；按 manifest 检测旧文件是否被旧镜像改过（见 §2）。
4. **未知/更新 schema**：拒绝启动（不降级、不覆盖），保留证据，`/health` 失败。
5. **DB 损坏/半写**：备份为 `.broken-<ts>`，fail-closed 等人工；**不自动重新生成 uuid/path/secret**。
6. **有 DB 且旧文件 hash 与 manifest 不一致**（回滚期间旧镜像写过）：
   - **先处理 pending export/outbox**：若存在则从 DB 重试导出直到完成；此时不进入重导入；
   - 只有 DB 确认无 pending（`export_pending=0`）且 manifest 完整时，hash 不一致才视为
     “回滚期间旧镜像写过”：备份当前 DB -> 按本 ADR 的回滚后再升级策略处理；
   - **推荐默认**：以旧 JSON 为准重新导入并写事件；任何解码/校验失败 fail-closed 交人工。
     该策略随 M2-6 迁移/回滚方案一起演练并经 Monorepo 专家独立核验，核验通过后按授权直接推进；
     偏离推荐或校验失败 fail-closed 停下报。

### 2. 过渡期写穿与回滚

- DB 为运行时唯一权威；写穿由唯一 `legacy_export.py` 负责，导出旧格式 JSON（含非 JSON
  `secret`、`source_meta`、`local` 六键、`last_delays` mtime/`"x"`、`ipq` 三键、
  `.prune-state` 等）；导出失败 dirty/outbox 重试并上报。
- **导出与 manifest 的崩溃一致性（M2-1/M2-6 必做）**：
  - 每次导出按“临时文件 + fsync + `os.replace`”逐个落盘旧文件；
  - **最后**落盘 `runtime/legacy-export-manifest.json`；
  - DB 在命令提交时记录 `export_generation`/`export_pending`，导出成功后用命令确认 generation
    并清 pending；
  - manifest 记录各旧文件 hash/大小/导出时间；**manifest 自身不计入 hash 列表，但纳入备份和
    文件清单**；
  - 正常导出中途崩溃时重启先按 pending/outbox 从 DB 重试导出，不误判为回滚。
- **旧文件缺失/多出/被删**：
  - 缺失或无法读取 -> 保留 DB 状态并按 pending/诊断上报（不静默删行/清空）；
  - 多出文件 -> 记诊断但不自动删除；
  - 已删除且 manifest 有记录的旧文件按缺失处理；
  - 旧镜像回滚后修改旧文件、再次升级时按 §1.6 处理。
- **崩溃点测试**：每个旧文件写完但 manifest 未写；manifest 写前/写后；正常导出后再启动不误判；
  pending 时重启重试导出；旧文件缺失/多出/被删。

### 3. 生产回滚与审批边界

- 生产不双写两套权威；双跑只用于测试差分。旧 JSON 后端仅保留测试对照/迁移工具，**不作为生产
  回退开关**；生产回滚走旧镜像（`MPOOL_TAG`），其写入的旧文件按 §1.6 处理。
- `last_delays.json` 导出若延迟未变化不重写或用 `os.utime` 固定测量时间；`source_meta` 导出不改
  “导入时间”语义；`secret` 原子写且不轮换；旧数据文件不删除。
- 停止写穿、清理旧文件、删除旧路径/旧磁盘数据各自需单独审批；默认写穿至少保留一个稳定观察周期。
- **演练**：sanitize 旧状态 fixture + 临时根目录 round-trip（旧文件 -> 迁移 -> 操作 -> 导出 ->
  旧镜像读入 -> 再升级检测）；M2-6 发布前在临时容器/复刻目录演练。按主人授权（msg_671dde7a8469）：
  全部阶段完成、门禁/契约/场景验收绿、备份与临时根/复刻目录 round-trip 演练通过、并经 Monorepo
  专家独立核验通过后，直接推进 M2-6 cutover 与最终 release，不再逐节点等主人审批；M2-6 仍须完成
  备份/演练/迁移回滚验证（失败 fail-closed 立即报），发布前 release 计划与最终证据发 Monorepo 专家
  确认；停写/退场/删旧数据仍需另行审批；danger 区不动；开发轮不碰 NAS。
- M2-6 预检：镜像内 `python3 -c 'import sqlite3'` 可用、NAS bind mount 上 WAL 建库/写入/checkpoint
  可用；不可用则按审批矩阵第 4 项先报批，不改 Dockerfile/入口。

## 后果

- 启动逻辑必须 fail-closed、留下证据、可人工恢复；身份/secret 不得静默重建。
- 导出与 manifest 的写入顺序是硬契约，崩溃点测试必须覆盖。
- “回滚后再升级”默认策略随 M2-6 迁移/回滚方案一起演练并经 Monorepo 专家独立核验，通过后按主人
  授权直接推进；校验失败/偏离 RFC fail-closed 停下报。
