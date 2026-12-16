# ADR 0005：控制面智能（健康画像/策略/reconcile 默认与参数、诊断码、保留期、脱敏）

- 状态：已采纳（RFC v2.1，2026-12-16；M0-1 落文档）
- 关联：[`docs/INTELLIGENCE_DEFAULTS.md`](../INTELLIGENCE_DEFAULTS.md)、[`docs/API_CONTRACT.md`](../API_CONTRACT.md)

## 背景

RFC v1 评审要求：智能化只做确定性控制面逻辑；LLM/agent 只用于诊断解释、建议、编排，**不进实时
转发/路由热路径**；默认值必须 opt-in，旧条目无新字段时行为字节级不变。

## 决定

### 1. 能力边界与默认原则

- 控制面智能 = 确定性统计/状态机/策略引擎/自愈 reconcile；不引入外部模型依赖到运行热路径。
- **原则**：诊断/记录默认开；改变流量路径/成员集合的动作默认关或显式 opt-in；旧条目无新字段时
  行为字节级不变。
- 能力开关默认表与参数默认值见 [`docs/INTELLIGENCE_DEFAULTS.md`](../INTELLIGENCE_DEFAULTS.md)，
  摘要：
  - 只读 `/api/v1/diagnose` 始终开；`events`/`decisions` 默认开（保留期与脱敏见下）；
  - 节点健康画像采集默认开（只记录、不改成员，仅从已有测速/IPQ 派生，不新增探测；额外主动探测
    需显式开启且受预算/并发上限）；
  - 既有看护等价动作默认开（与现网一致）：核心死重启（5s 间隔、10..300s 退避）、日志轮转、
    reload 后 listener 核对；
  - reconcile 探测/报告默认开（observe）；自动改配置/重载/重建 listener（新增漂移修复）默认关
    opt-in（`reconcile.mode=apply` 需主人确认）；
  - policy 自动选成员/重平衡默认关 opt-in（全局 `policy.mode=off|shadow|apply` 默认 `off`；
    `policy_json` 空走旧算法）；
  - chain 自动应用/改 via 默认关、**永久 opt-in**（只建议/诊断/决策，不自动改 via）；
  - 国家分区 `country_zones` 保持现状默认 0，不自动打开；无候选/数据不足保留上次生效集合、
    标 `degraded`，不清空/不硬塞。

### 2. 参数默认值（入 settings 可调；v1 不加额外探测成本）

- 健康画像：EWMA `alpha=0.3`；窗口 20 样本或 3600s（先到者）；`min_samples=5`（不足不判失败/
  健康）；连续失败 3 -> `quarantined`；连续成功 2 -> 恢复；`quarantined` 冷却 300s 后仅受限探测；
  连续失败 6 或 24h 无成功 -> `dead`；`dead` 探测 1800s；延迟劣化取 `max_ms` 或 1.5×+滞回；
  样本陈旧不回退健康；状态转换写 `decisions`。
- 条目策略：`min_success_rate=0.6`；`max_ewma_ms=settings.max_ms`；换手滞回 100ms 或 20%；
  成员变更冷却 60s；每轮最多调整 1–2 个成员；`min_ipq_score` 仅在显式配置且 IPQ 有数据时生效，
  IPQ 关闭/无数据按未知并警告；无候选保留上次 + `degraded`。
- 自愈：新增漂移修复默认只报告；opt-in 后全局/条目重载尝试 ≥30s 间隔、失败退避 10..300s、
  风暴上限 5 次/10min，超过暂停并报 `diagnose`；每次动作写 `decision`；外部占端口永不抢占，
  只报 `listener_foreign`。

### 3. 诊断码与“未知≠正常”

固定语义诊断码（区分“没查”）：`core_down`、`config_missing`、`reload_failed`、
`listener_foreign`、`listener_missing`、`listener_unchecked`、`state_write_failed`、
`state_migration_failed`、`source_stale`、`no_candidates`、`policy_degraded`、`ipq_disabled`、
`ipq_no_data` 等。`config` 漂移定义（期望配置 vs 实际可解析配置 或最近 reload 结果）在实现
PR 与测试中写清，不造假字段；`unknown`/未查不得冒充健康/成功。

### 4. 数据保留期与脱敏

- `events` 默认保留 14 天或 10k 行，`decisions` 默认保留 30 天或 5k 行；低优先级清理任务 +
  上限测试，避免 NAS DB 无界增长。
- `probe_samples` 保留默认：每节点最近 200 条且最近 7 天、总行数上限 500,000；低优先级清理任务
  与上限测试（见 `docs/STATE_MIGRATION_MATRIX.md`）。
- **脱敏**（不得入库/日志）：订阅 URL token、`ipq_ipapi_key`、`secret`、`cf_base`、controller
  地址、Host。注意：v1 API 保持 `settings.ipq_ipapi_key` 在 `/settings` 与 `status.settings`
  原文返回（脱敏属契约/安全变更，需主人批准，不在 M0-1 顺手改）；脱敏指 DB/events/decisions/
  日志与新增只读端点输出。

### 5. API 与审批

- 新增只读 `GET /api/v1/diagnose`、`GET /api/v1/decisions`（脱敏）；可选 `/events` 视需要。
- 按主人授权（msg_671dde7a8469）：M2-6 cutover 与最终 release 在全部阶段完成、门禁/契约/场景绿、
  备份与临时根/复刻目录 round-trip 演练通过、Monorepo 专家独立核验通过后直接推进，不再逐节点等
  主人审批（M2-6 仍须完成备份/演练/迁移回滚验证，失败 fail-closed 立即报；发布前 release 计划与
  最终证据发 Monorepo 专家确认）；M3 保持默认 opt-in（`policy` off/shadow、`reconcile` observe、
  `chain` 手动），无需打开；停写/退场/删旧数据与 danger 区按审批矩阵另行请示（见
  [`docs/APPROVAL_MATRIX.md`](../APPROVAL_MATRIX.md)）。

## 后果

- v1 默认不改变任何既有流量/成员选择行为；新能力以 observe/shadow/opt-in 逐步开放；
- 所有决策/动作可追溯（events/decisions），保留期与脱敏是入库契约的一部分。
