# mihomo-pool 17 PR 计划（RFC v2.1 §8）

> M0-1 文档基线（M0-2 补丁同步口径），基线 `master` `28b9c07`。本表把 RFC v2.1 的 17 个 PR
> 固化为仓库内计划。
> 每个 PR：仓库内可逆、独立可回滚、门禁绿 + 新测试/契约绿、不碰生产/NAS/危险区。
> 负责环节：默认 autoloop `mihomopool.develop` → `mihomopool.check` → `mihomopool.merge`
> （仅推 `origin`，不推 `master`）。**主人授权口径（msg_671dde7a8469）**：全部阶段完成、
> 门禁/契约/场景验收绿、备份与临时根/复刻目录 round-trip 演练通过、并经 Monorepo 专家独立
> 核验通过后，直接推进 M2-6 cutover 与最终 release，不再逐节点等主人审批；安全前提与保留的
> 审批项见 [`docs/APPROVAL_MATRIX.md`](APPROVAL_MATRIX.md)。

> **编号核对（M0-1 实测记录，M0-2 补丁确认）**：RFC 正文/任务书写的“16 个 PR”是计数笔误，
> RFC §8 表实际列出 17 个编号行：M0-1、M0-2、M1-1、M1-2、M2-1..M2-6、M3-1..M3-3、M4-1/M4-2、
> M5-1/M5-2。**以 §8 表的 17 个编号行为准**（顺序与 M2 拆分不变），本表逐条保留全部 17 项
> （不擅自合并/删除）；差异原始记录见
> [`docs/plan/m0-1-docs-contract-baseline.md`](plan/m0-1-docs-contract-baseline.md)。

## 1. PR 表（17 个）

| 阶段 | PR | 内容范围 | 验收 | 主要风险 | 负责环节 / 审批 gate |
| --- | --- | --- | --- | --- | --- |
| M0 | **M0-1 文档与契约基线** | 本文档集：`docs/ARCHITECTURE.md`、`docs/adr/0001..0006`、`STATE_MIGRATION_MATRIX.md`、`API_CONTRACT.md`、`APPROVAL_MATRIX.md`、`INTELLIGENCE_DEFAULTS.md`、`TEST_PLAN.md`、`PR_PLAN.md`、`tools/baseline_stats.py`、必要 `tests/test_docs.py` | 无行为变化；文档齐全且与 RFC v2.1 一致；基线数字由脚本复算；三条门禁全绿 0 skip；PR 开好并交 `mihomopool.check` | 文档与代码事实偏差（已记录 `logs` vs `log_health` 等）；范围外改动 | dev/check/merge（可逆，无需主人审批） |
| M0 | **M0-2 契约快照与架构护栏** | 用现有 handler + FakePool/临时目录冻结每条路由关键响应/错误/鉴权/静态路径；状态文件/路由数守卫；架构测试骨架 | 快照能红能绿（反向验证）；827+ 绿；无新依赖；`test_docs` 既有断言保持 | 快照把错误行为固化；FakePool 注入范围 | dev/check/merge |
| M1 | **M1-1 组合根与去 import 副作用** | 包骨架、`create_app`/handler factory/`make_server`、`server.py` 变薄、`POOL` 显式注入、测试迁移 `srv.POOL`、去掉 `run_all` import flock（若过大拆两 PR） | import 任意模块不写盘/不建 runtime；契约不变；测试临时目录；827+ 全绿（若过大拆两 PR） | 高风险：全局单例/路由注入/测试迁移面大 | dev/check/merge |
| M1 | **M1-2 纯领域抽取与差分** | 抽 config/phase、entry plan、country zone、评分/可用性、格式/视图模型；旧 `Pool` 委托；domain 无 IO/环境/时间 | domain 单测 + 旧/新差分；431 相关断言改入口不改语义；domain 单测 ≤3s | 行为差分漏项；domain 纯度 | dev/check/merge |
| M2 | **M2-1 Store/迁移/导出基础（不切运行时）** | schema v1、migration framework、repo、events/decisions、WAL/权限/备份恢复、`legacy_export`（secret/source_meta/local/last_delays mtime/ipq/.prune-state）、downgrade manifest、回滚检测 | 全旧文件 fixture 迁移、损坏/空/半写/旧 wrapper、备份恢复、export 重试、`last_delays` mtime、幂等/未知版本拒绝；尚未接路由 | 高风险：迁移输入形状/崩溃一致性 | dev/check/merge（不切运行时） |
| M2 | **M2-2 命令/查询层 + settings/entries/disabled/zones 切换** | Store 写事务 + effect 边界；切换四类；跨表事务/apply 失败补偿；`state_write`/`state_errors` 投影；测试用双后端开关 | 旧 JSON vs SQLite 差分一致；保存/apply 回滚、分区同步、设置保存、并发写；契约快照不变 | 高风险：双后端差分/跨表一致性 | dev/check/merge |
| M2 | **M2-3 sources/nodes/meta/source_meta/local-node 切换** | sources、节点合并索引（含 provider）、`sources.json`/`source_meta.json`、`local-node.yaml` 原子生成；保留 `configs/sources/*` | 添加/导入/合并/刷新/删除/重复导入/旧单 source；provider；`source_meta` 缺失回退 mtime；重写后 reload；API 字段快照 | 来源索引/文件权威边界、provider 节点 | dev/check/merge |
| M2 | **M2-4 local/secret/delays/ipq/history 切换** | local/secret/last_delays/ipq 三缓存+TTL/历史 `.prune-state`；接 `legacy_export` 全量；删旧直接写路径；修 `refresh_delays` 持锁调 IPQ | 身份保留/`cf_base`/坏文件证据；secret 缺失/空/权限；`"x"`/陈旧/时间戳导出；IPQ 缓存/TTL/预算/health；历史失败不失败导入；旧镜像回滚演练 | 高风险：身份/secret 不丢、历史文件唯一权威 | dev/check/merge |
| M2 | **M2-5 调度/看护/后台线程与 effect runner** | auto_loop/autotest/supervise/startup/autoreload 拆 scheduler+effects；假时钟；single-flight；保持 SUPERVISE/`auto_test` 语义；关停清理 | 假时钟：核心死亡重启退避/恢复/风暴；自动测速轮次；IPQ 不阻塞保存；reload 并发；历史清理不挡写；可关线程测试 | 调度语义变化/并发单飞 | dev/check/merge |
| M2 | **M2-6 切默认后端 cutover** | 默认 SQLite + `legacy_export`；旧 JSON 后端**仅保留测试对照/迁移工具，不作生产回退开关**；启动迁移/备份/健康检查；不删旧文件 | 空装/升级/重复启动幂等/失败 fail-closed/回滚后升级策略；**预检**：镜像内 `python3 -c 'import sqlite3'` 可用、NAS bind mount 上 WAL 建库/写入/checkpoint 可用（不可用则按审批矩阵第 4 项先报批，不改 Dockerfile/入口）；全门禁+差分；本地/临时容器真迁移演练（含备份与临时根/复刻目录 round-trip） | 高风险：生产切换/回滚/迁移 | dev/check/merge；**主人授权（msg_671dde7a8469）**：全部阶段完成、门禁/契约/场景绿、备份与临时根/复刻目录 round-trip 演练通过、Monorepo 专家独立核验通过后，直接推进 M2-6 cutover 与最终 release，不再逐节点等主人审批；仍须备份/演练/迁移回滚验证（失败 fail-closed 立即报），发布前 release 计划与最终证据发 Monorepo 专家确认；预检不可用/必须改部署件先报批；danger 区不动 |
| M3 | **M3-1 画像/健康状态机** | 从测速/延迟/IPQ 派生画像与 EWMA/窗口/连续失败/冷却状态机；只读记录不改成员；fake clock 单测 | 状态转移/无样本/陈旧/`"x"`/IPQ 缺失语义/确定性；旧 `status` 字段不变 | 状态机语义/保留期 | dev/check/merge（只读记录，不改成员） |
| M3 | **M3-2 策略引擎 v1（opt-in）** | `policy_json` 解析/校验；opt-in；shadow/apply；选成员/重平衡决策；`entry_policy_state`/`decisions`；不改 chain 生效集合；auto-zone 接入保持等价 | 旧条目无 policy 字节级不变；无候选保留上次+`degraded`；滞回/冷却；决策可追溯；分区既有契约不变 | 高风险：策略改成员；默认 off/shadow 必须守住 | dev/check/merge；M3 保持默认 opt-in（policy off/shadow，apply 模式不打开），**无需打开、无需逐节点主人审批**；若要把默认改为 apply/自动动作另按第 7 项报批 |
| M3 | **M3-3 diagnose/reconcile** | `/diagnose`、`/decisions`；事件码/证据/时间戳/严重度/未知≠正常；reconcile 安全动作白名单/退避/风暴/与 scheduler 集成；默认 observe/既有等价动作；最小诊断卡可 M4 | 场景：核心死/配置漂移/监听口占/缺失/写失败/来源陈旧/无候选；自动动作限次/退避/不抢端口；脱敏；只读 diagnose 默认可用 | 高风险：自动动作默认 observe、外部端口不抢占 | dev/check/merge；v1 默认 observe/既有等价动作（opt-in 不打开），**无需逐节点主人审批**；若启用自动改配置/重载/重建 listener 另按第 7 项报批 |
| M4 | **M4-1 面板 ESM 拆分 + 工具/测试适配** | `static/js` 模块、事件委托、index 壳化保留主题 bootstrap；`panel_js`/5 smoke/`ui-audit`/`test_docs` 同步改；静态 MIME/路径/鉴权回归 | 原有文案/交互场景全过；模块语法/import 图；无内联 handler；`ui-audit`/`contrast` 绿；Node 20+26 | 高风险：面板回归/样式禁令/静态边界 | dev/check/merge |
| M4 | **M4-2 单入口 panel smoke + 测试收敛 + 面板诊断** | 5 smoke 合为一个多场景入口；`test_panel_js` 单 Node 调用；纯 presenter 直测；诊断卡 | 场景可区分；43→1；`panel_js` 15.4→目标 ≤2s；`ui-audit` 覆盖 `static/js` | 面板 smoke 覆盖缩减风险 | dev/check/merge |
| M5 | **M5-1 删旧实现与收口** | 删除旧 `Pool`/旧写路径/无用 helper/测试（前提新架构全走通；`legacy_export` 保留写穿至少一个稳定观察周期、不删旧状态数据文件，退场待审批）；更新架构守卫 | 删后等价替代测试全绿；无引用/无 import 副作用；规模预算；`legacy_export` 回滚演练仍通；不删生产数据文件 | 高风险：删旧遗漏/回滚能力 | dev/check/merge；保留写穿至少一个稳定观察周期、退场前保留导出；停写/退场/旧文件清理/删旧数据按第 2 项另行审批；danger 区不动 |
| M5 | **M5-2 提速与文档/skill 收口** | listeners 进程内化+时钟/减子进程；import_convert/docker 热点；README/deploy README/`.dsh/skills`/`pipeline.conf` 同步（只写项目差异、门禁引用 `pipeline.conf`、不改事件源） | 全门禁绿且 ≤25s（记录参考机）；fast ≤3s；SKIP 仍失败；文档测试绿 | 文档/规则与实现漂移、性能目标误当硬门禁 | dev/check/merge |

## 2. 工作量、顺序与金丝雀护栏

- **顺序**：M0-1/M0-2 → M1-1（可拆两 PR）/M1-2 → M2-1..M2-5 → M2-6（条件齐备后按授权直接推进）
  → M3-1..M3-3 → M4-1/M4-2 → M5-1（保留写穿/另行审批项）/M5-2。M0/M1 确认后即可启动；M2-6
  cutover 与最终 release 在门禁/契约/场景绿、备份与临时根/复刻目录 round-trip 演练通过、Monorepo
  专家独立核验通过、发布前计划与最终证据经专家确认后直接推进，不再逐节点等主人审批；M3 默认
  opt-in 无需打开；停写/退场/删旧数据仍按审批矩阵另行请示；danger 区不动。
- **工作量**：约 17 个开发轮（每 PR 一轮，返工另计）；高风险 PR：M1-1、M2-1、M2-2、M2-4、M2-6、
  M4-1。**不把 M2 合并成 3 个大 PR**（保持独立可回滚）。
- **金丝雀护栏**：
  - M2-1..M2-5 新旧并行仅用于测试差分，**生产同一时刻只有一个权威**；
  - 每个 PR 门禁 + 契约快照绿；M2-6 前做临时根完整 round-trip 演练；
  - 生产迁移随 M2-6 cutover 按主人授权条件推进（备份/演练/迁移回滚验证、失败 fail-closed 立即报，
    发布前 release 计划与最终证据发 Monorepo 专家确认）；开发轮不碰 NAS/生产；不 tag（发布轮才打 tag）；
  - 旧 JSON 后端只作测试对照/迁移工具，不作生产回退开关；生产回滚走旧镜像 `MPOOL_TAG`。
- **上线后只读 postcheck**：发布轮上线后、交接产品体验前必须跑 `tools/prod_postcheck.py`
  （只读 GET、不写生产、不触发刷新；`--base-url`/`MPOOL_BASE_URL`、`--expect-commit`/
  `MPOOL_EXPECT_COMMIT`、`--baseline tools/prod_postcheck_baseline.json`；token 只从
  `MPOOL_TOKEN` 读、不打印）；逐项 `PASS/FAIL` 且任何不一致/缺字段/未知值 exit 非 0，
  完整脱敏输出保存到发布回执/item。它与隔离 18077 前置、`tools/listeners-watch.py`、
  面板/`/health`/`/api/v1/status` 检查缺一不可。检查项、字段映射与负例红绿见
  `docs/plan/item217-postcheck.md`；端口条目 probe 基线口径（默认只对 deploy 会探的 22001 要求
  `probe_ok:true`，新部署未 probe 的 `{}` 合法，`probe.ok=false`/基线要求却缺失仍 FAIL）见
  `docs/plan/item225-postcheck-probe-baseline.md`。后台自动测速首轮 geo 被 45s 预算截断时的有界
  跟随补齐（最多 2 次 `check_ip_quality(scope=有延迟节点)`，不重测延迟、不伪造 ok）见
  `docs/plan/item226-auto-geo-followup.md`，它让自动测速后 postcheck 的 `geo_delayed`/`geo_health`
  不必依赖人工再点一次「测速全部」；节点页单节点测速后其它节点延迟保持可见（可见延迟
  `last_delays` 打底 + 本轮 `cache` 覆盖同名、全量替换整批、前端完成后释放会话覆盖并保留顺序锁）见
  `docs/plan/item228-delay-visibility-after-scoped-test.md`。
- **每 PR 交付要求**：PR 链接、head SHA、改动摘要、三条门禁完整数字与耗时、新增/更新测试、
 是否触及审批/危险区、回滚方式；按 `mihomopool-dev` 交棒 `mihomopool.check`（不自己 emit）。

## 3. M0-1 本轮边界

本轮只做 M0-1，不做 M0-2；不改运行代码/行为/默认值/生产/NAS；不 tag、不发布。文档命名与 RFC
的对应关系、发现的基线偏差（如 `status.logs` vs RFC `log_health` 命名）记录在
`docs/plan/m0-1-docs-contract-baseline.md` 与 PR 描述中，不擅自改目标或运行代码。
