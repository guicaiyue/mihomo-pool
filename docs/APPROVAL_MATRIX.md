# mihomo-pool 审批矩阵与危险区对照（RFC v2.1）

> M0-1 文档基线，基线 `master` `28b9c07`。本表把 RFC §9 的「主人需拍板的节点」与仓库根
> `pipeline.conf` 的 `danger` 清单放在一起，供开发/检查/合并/发布轮判断“能自主做”还是
> “先停下问人”。**本轮不改 `pipeline.conf`**；文末列出后续建议补全项。
>
> **授权口径更新（M0-2 补丁，2026-12-17）**：按主人授权（msg_671dde7a8469），全部阶段完成、
> 门禁/契约/场景验收绿、备份与临时根/复刻目录 round-trip 演练通过、并经 Monorepo 专家独立核验
> 通过后，**直接推进 M2-6 cutover 与最终 release，不再逐节点等主人审批**；M2-6 仍需完成备份/
> 演练/迁移回滚验证（失败 fail-closed 立即报），发布前把 release 计划与最终证据发 Monorepo 专家
> 确认；M3 默认 opt-in 无需打开；`legacy_export` 保留写穿至少一个稳定观察周期、不删旧状态数据；
> 停写/退场/删旧数据仍需另行审批；danger 区不动，必须改部署件先报。**“直接发布”不是跳过安全
> 前提**：校验失败/偏离 RFC 仍 fail-closed 停下报。

## 1. 仓库内可自主 vs 需主人批准

**仓库内可逆 PR 自主**（按 autoloop 流程开发 → 检查 → 合并，门禁绿 + 契约快照绿即可）：

- 不改变生产数据/端口/部署入口/鉴权/API 旧契约的代码与文档改动；
- 文档、测试、注释、可逆重构、默认关闭的新能力实现（如 observe 模式、opt-in 能力骨架）；
- M0-1、M0-2、M1-1/M1-2、M2-1..M2-5、M3-1 等不触发生效默认切换/生产写入的阶段；
- M2-6 cutover 与最终 release 在满足主人授权前提（全部阶段完成、门禁/契约/场景绿、备份与临时根/
  复刻目录 round-trip 演练通过、Monorepo 专家独立核验通过、发布前 release 计划与最终证据经专家
  确认）后直接推进，不再逐节点等主人审批；
- M3 保持默认 opt-in（`policy` off/shadow、`reconcile` observe、`chain` 手动），无需打开、无需
  逐节点审批；
- 单测/架构守卫/快照补充、性能优化（不删测试、不弱化断言）。

**需主人批准**（先问人，不凭猜测动手；开发轮不碰 NAS/生产）：

- 停写/退场 `legacy_export`、清理旧状态/历史文件、删除旧路径/旧生产数据；
- `secret` / `local` 身份轮换或重建；
- 改动入口/部署件（`server.py` 启动命令、`Dockerfile`、`start.sh`/`stop.sh`/`deploy.sh`/
  compose/`.env`/`MPOOL_TAG`/`configs/ports.conf` 端口段、`bin/mihomo` 内核升级）；
- 鉴权/公开路径边界（`auth`/`MPOOL_TOKEN`/`/health`/`local-node.yaml`/`local-merged.yaml`/`static`）；
- API 契约变更（`ipq_ipapi_key` 脱敏、`state_write/errors/history` 结构、既有响应加必现键/改语义）；
- 把 M3 默认从 opt-in 改为 apply/自动动作启用等默认行为变化（保持 opt-in 无需打开）；
- 来源原文入 DB blob（方案 B）；
- M5 删旧代码/旧数据（仓库内删旧代码按流程可逆，但 `legacy_export` 退场前须保留导出，不删生产
  数据文件；停写/退场/删旧数据另行审批）。

## 2. RFC §9 十项审批矩阵

| # | 事项 | 触发时机 | 建议/推荐 | `pipeline.conf` danger / 关联边界 | 执行要求 |
| --- | --- | --- | --- | --- | --- |
| 1 | 生产首次建 DB/迁移、备份、回滚方案（release 时） | M2-6 上线前 | 按主人授权（msg_671dde7a8469）：全部阶段完成、门禁/契约/场景绿、备份与临时根/复刻目录 round-trip 演练通过、Monorepo 专家独立核验通过后直接推进 M2-6 cutover 与最终 release，不再逐节点等主人审批；M2-6 仍须完成备份/演练/迁移回滚验证，失败 fail-closed 立即报；上线前备份 `runtime`/`configs`，回滚 `MPOOL_TAG` 后旧镜像可读导出；开发轮不碰 NAS | danger：动生产 pool（端口条目 22000-22999、`runtime/config.yaml`、`deploy.sh`、`start.sh/stop.sh`）、NAS compose/.env 与 `MPOOL_TAG`；删数据（`configs/sources`、`configs/history`、`runtime/port_entries.json`、`runtime/disabled_nodes.json`） | 开发/检查/合并轮不做生产迁移；上线仅走发布轮 v* tag 链路；发布前 release 计划与最终证据发 Monorepo 专家确认；直接发布不跳过安全前提，校验失败/偏离 RFC 停下报；danger 区不动 |
| 2 | 停写/退场 `legacy_export`、清理旧状态文件 | 观察周期后（M5 之后另议） | 默认保留写穿至少一个稳定观察周期；停写/删数据单独审批；danger 清单补全（settings/port_entries/disabled/last_delays/ipq/local/secret/source_meta/sources.json/.prune-state 等） | danger 当前已列 `configs/sources`、`configs/history`、`runtime/port_entries.json`、`runtime/disabled_nodes.json`；全文见 §3 补全建议 | 不主动删旧文件；退场/停写必须主人批准并单独 PR/发布说明 |
| 3 | `secret` / `local` 身份轮换 | 永不默认 | 原值保留、导出保留非 JSON `secret`；DB 损坏不得自动换身份；轮换需主人同意 | danger 覆盖面板登录门禁/`MPOOL_TOKEN`、`runtime/config.yaml`；`secret`/`local` 身份属数据保留项（建议补入 danger） | 任何轮换/重建（含损坏时静默重建）都需主人批准；迁移/损坏走 fail-closed + 证据 |
| 4 | 改动入口/部署件（`server.py` 启动命令/`Dockerfile`/`start/stop`/`deploy`/compose/`.env`/`MPOOL_TAG`/`ports.conf` 端口段） | 如 `python:3.12-alpine` 缺 sqlite3 需改 Dockerfile 等 | 默认不改；主人授权不覆盖 danger 区与部署件，若必须改先报批；先验证镜像 `python3 -c 'import sqlite3'` 与 NAS bind mount WAL 可用性 | danger 已覆盖 `runtime/config.yaml`、`deploy.sh`、`start.sh/stop.sh`、NAS compose/.env 与 `MPOOL_TAG`、`bin/mihomo`；`Dockerfile`/`configs/ports.conf` 端口段建议补入 | 不改入口/部署件；M2-6 预检不可用时 fail-closed 停下报批，不擅自改 Dockerfile/入口 |
| 5 | 鉴权/公开路径边界（`auth`/`MPOOL_TOKEN`/`/health`/`local-node.yaml`/`local-merged.yaml`/`static`） | 任何变更 | 保持不变；ESM 后登录前静态资源可取、401 回登录层；`_learn` 时序变化单列说明 | danger 含“面板登录门禁与 `MPOOL_TOKEN`”；`_learn` 鉴权前观察是既有边界 | 任何变更（含 `_learn` 改鉴权后、新增公开路径、脱敏）先请主人批准并更新快照 |
| 6 | API 契约变更（`ipq_ipapi_key` 脱敏、`state_write/errors/history` 结构、既有响应加必现键） | 如需变更 | v1 不改旧契约；脱敏属安全/契约变更，单独请主人批准并更新快照/面板 | 无直接 danger 条目，但受“不破坏既有客户端契约”约束；见 `docs/API_CONTRACT.md` §1.3 | 只允许加法；破坏性/语义变更先问人；M0-2 冻结现响应（含 `logs` 命名偏差记录） |
| 7 | 默认行为变化（`policy`/`reconcile` apply/`chain`/探测节奏） | M3 上线前 | M3 保持默认 opt-in（`policy` off/shadow、`reconcile` observe、`chain` 手动），无需打开、无需逐节点主人审批；若要把默认改为 apply/自动动作启用再按本项报批 | 自动动作默认关；国家分区默认 0；改默认会改变生产流量/端口 | 保持 opt-in 默认与 v1 行为/字节级不变（旧条目无新字段不变）；任何非默认启用另行请示 |
| 8 | 回滚后再升级的旧文件处理 | M2-6 前 | 推荐默认：先处理 pending/outbox；无 pending 且 manifest 完整时检测到回滚期间修改 -> 备份 DB -> 以旧 JSON 为准重新导入并记事件；解码/校验失败 fail-closed 立即报 | 属迁移/回滚方案（第 1 项）范围 | 该策略随 M2-6 迁移/回滚方案一起演练并经 Monorepo 专家独立核验，通过后按主人授权直接推进；失败/偏离推荐 fail-closed 停下报 |
| 9 | 来源原文入 DB blob（方案 B） | 不采用 | v2 采用方案 A：`configs/sources/*.yaml` 与 `configs/history/*` 保留内容文件权威；若改 B 需主人确认 | danger 含删 `configs/sources`、`configs/history`；方案 B 属存储架构/数据边界变更 | 不擅自改方案；M0-1 文档/ADR 记录方案 A；改 B 前请示 |
| 10 | 仓库内删旧代码/旧 JSON 读路径 | M5-1 | 可逆、按流程做；`legacy_export` 退场前必须保留导出；不删生产数据文件 | danger 已列删 `configs/sources`、`configs/history`、`runtime/port_entries.json`、`runtime/disabled_nodes.json`；`runtime/port_assignments.json` 删除需单独审批 | M5-1 保留删除守卫；不删生产数据；legacy_export 退场另按第 2 项审批 |

## 3. `pipeline.conf` danger 对照与建议补全

当前 `pipeline.conf` 的 `danger`（原文口径，M0-1 不改文件）：

1. 动生产 pool：端口条目用 `22000-22999`（NAS 上 `20000-20031` 被另一个 mihomo、`21063` 被
   Home Assistant 占着，别照本机默认的 `20000-20999` 开；`runtime/config.yaml`、`deploy.sh`、
   `start.sh/stop.sh`）；
2. NAS 上的 compose/`.env` 与 `MPOOL_TAG`（`/vol1/1000/docker/mihomo-pool/`）；
3. 删数据（`configs/sources`、`configs/history`、`runtime/port_entries.json`、
   `runtime/disabled_nodes.json`）；
4. 面板登录门禁与 `MPOOL_TOKEN`；
5. 内核二进制升级 `bin/mihomo`。

对照结论：

- RFC §9 第 1/2/4/5 项已被现有 danger 的端口/生产件/删数据/登录门禁/内核条目覆盖；
- 第 3 项（`secret`/`local` 身份）、第 6 项（API 契约变更）、第 7 项（默认行为变化）、
  第 8 项（回滚后再升级策略）、第 9 项（方案 B）不在当前 danger 文案里，但属流程审批节点，
  在本文 §2 记录，实施前按节点请示；
- **后续建议**（不在 M0-1 修改）：M2-6/审批矩阵落地时，把 `runtime/settings.json`、
  `runtime/port_entries.json`、`runtime/disabled_nodes.json`、`runtime/last_delays.json`、
  `runtime/ipq.json`、`runtime/local.json`、`runtime/secret`、`runtime/source_meta.json`、
  `configs/sources.json`、`configs/history/.prune-state.json`、`configs/ports.conf`（端口段）、
  `Dockerfile` 等补进 danger 文案；补全前仍按本矩阵执行。

## 4. 开发/检查/合并/发布轮的操作边界

- **开发轮**：只做本 PR 范围；不碰生产/NAS、不 tag、不直接写 `runtime/`/`configs/`/`bin/`/`.env`
  （也不让它们进提交）；需要决定的事项用回执 `ask` 提问并结束本轮到人回答。
- **检查轮**：新会话按证据核门禁/契约/范围；不替开发补业务；不自行批准审批项。
- **合并轮**：仅在检查通过后把分支合回 `master`（`origin`），解冲突并重跑门禁；不发布。
- **发布轮**：在已过门禁的 `master` 提交打 `v*` tag 推 `origin`（上线开关）；M2-6 cutover 与最终
  release 在主人授权前提齐备后直接推进（M2-6 仍做备份/演练/迁移回滚验证，发布前 release 计划与
  最终证据发 Monorepo 专家确认，失败 fail-closed 立即报）；停写/退场/删旧数据按第 2 项另行审批；
  danger 区不动；上线失败回执写“没上线：”并恢复 `MPOOL_TAG`。
- 危险区/审批项一旦出现：**先写回执 `ask` 问人，不擅自执行**；同一阻塞已有 open 卡片时不重复
  提问（用 `later` 约好核实，不自行定时重试）。
