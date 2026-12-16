# mihomo-pool 控制面智能：能力开关、默认参数与诊断码（RFC v2.1 §5）

> M0-1 文档基线，基线 `master` `28b9c07`。本轮只登记默认值与契约，不实现新行为、不改现有
> `DEFAULT_SETTINGS` 默认值。决策背景见 [ADR 0005](adr/0005-control-plane.md)。
> 原则：诊断/记录默认开；**改变流量路径/成员集合的动作默认关或显式 opt-in**；旧条目无新字段时
> 行为字节级不变；LLM/agent 只用于诊断解释、建议、编排，不进实时转发/路由热路径。

## 1. 现有 `DEFAULT_SETTINGS` 基线（`mihomo_mgr.py`，不在 M0-1 改动）

| 键 | 默认值 | 说明 |
| --- | --- | --- |
| `max_ms` | `500` | 延迟门限（ms）；`node_availability`/策略/自动测速用 |
| `keywords` | `""` | 关键词过滤（旧字段保留） |
| `test_url` | `http://www.gstatic.com/generate_204` | 测速/探测 URL |
| `ttl_s` | `30` | 延迟缓存复用窗口（秒） |
| `node_name` | `""` | 本地节点显示名前缀 |
| `auto_test_s` | `300` | 自动测速周期（秒）；0 关闭 |
| `ipq_enabled` | `1` | 四源纯度评分开关（item 206 起只管纯度；节点出口 IP / 地理分析独立始终运行） |
| `ipq_ipapi_key` | `""` | ip-api 可选 key；v1 GET 原文返回（契约冻结） |
| `country_zones` | `0` | 国家分区开关，保持默认 0 |
| `country_threshold_ms` | `1000` | 国家分区阈值（50–10000 校验） |
| `country_bindings` | `{}` | 国家→端口绑定；写入整体替换成新 dict，不原地改默认值 |

> item 207（PR-C 节点级链式）不新增 `DEFAULT_SETTINGS` 键：节点链式是显式用户配置
> （`runtime/node_chains.json`），未配置节点保持直连；测速/端口条目/`GROUP_PROBE` 走同一份生效链。

## 2. 能力开关默认表（RFC §5）

| 能力 | 默认 | 备注 |
| --- | --- | --- |
| `GET /api/v1/diagnose` 只读 | **开（始终）** | 纯读、无副作用、无额外探测；issue 带 severity/证据时间/未知态；脱敏 |
| `events` / `decisions` | **开** | 记录既有写/失败/重载/自愈动作与策略决策；保留期见 §5；脱敏 |
| 节点健康画像采集 | **开（只记录，不改成员）** | 仅从已有测速/IPQ 派生，不新增探测；额外主动探测需显式开启且受预算/并发上限 |
| 既有看护等价动作 | **开（与现网一致）** | 核心死重启（5s 间隔、10..300s 退避）、日志轮转、reload 后 listener 核对；不改新动作 |
| reconcile 探测/报告 | **开（observe）** | 配置漂移/内核死/listener 缺失或占用/写失败/来源陈旧；只产诊断/决策 |
| reconcile 自动改配置/重载/重建 listener（新增漂移修复） | **默认关 opt-in** | v1 先 observe；主人确认后 `reconcile.mode=apply`；白名单动作 + 单飞 + 风暴上限；不杀/不抢外部占用端口（报 `listener_foreign`） |
| policy 自动选成员/重平衡 | **默认关 opt-in** | `policy_json` 空走旧算法；全局 `policy.mode=off\|shadow\|apply` 默认 `off`；仅显式开启 + 条目配置后生效；kill switch；旧条目/自动分区不变 |
| chain 自动应用/改 via | **默认关，永久 opt-in** | 只建议/诊断/决策；apply 仍由用户/显式策略触发；不自动改 via |
| 国家分区 `country_zones` | **保持现状默认 0** | 语义/手动同步接口不变；启用不自动打开；并入 policy 时保持“自动条目只有同步维护、手写 409、无节点删条目释放绑定/端口”契约 |
| 无候选/数据不足 | **保留上次生效集合，标 `degraded`** | 不清空/不硬塞；新条目从未生效则保留配置成员并报无候选；unknown 不冒充成功 |

## 3. 参数默认值（入 settings 可调；v1 不加额外探测成本）

### 3.1 健康画像

- EWMA `alpha = 0.3`；
- 窗口 `20` 样本或 `3600s`（先到者）；
- `min_samples = 5`（不足不判失败/健康）；
- 连续失败 `3` -> `quarantined`；
- 连续成功 `2` -> 恢复；
- `quarantined` 冷却 `300s` 后仅受限探测；
- 连续失败 `6` 或 `24h` 无成功 -> `dead`；
- `dead` 探测间隔 `1800s`；
- 延迟劣化取 `max_ms` 或 `1.5×` + 滞回；
- 样本陈旧不回退健康；状态转换写 `decisions`；
- `node_health.state` 区分 unknown/无样本、`"x"`、IPQ 关闭/无数据、样本陈旧，不默认 healthy/dead。

### 3.2 条目策略

- `min_success_rate = 0.6`；
- `max_ewma_ms = settings.max_ms`（默认 500ms）；
- 换手滞回：`100ms` 或 `20%`；
- 成员变更冷却：`60s`；
- 每轮最多调整 `1–2` 个成员；
- `min_ipq_score` 只在显式配置且 IPQ 有数据时生效；IPQ 关闭/无数据按未知并警告；
- 无候选：保留上次生效集合 + `degraded`，不清空/不硬塞；
- 不改写用户 `members` 候选集；派生生效成员放 `entry_policy_state.effective_members_json`。

### 3.3 自愈 reconcile

- 新增漂移修复默认只报告；
- opt-in 后全局/条目重载尝试间隔 ≥ `30s`；
- 失败退避 `10..300s`；
- 风暴上限 `5 次/10min`，超过暂停并报 `diagnose`；
- 每次动作写 `decision`；
- 外部占端口永不抢占，只报 `listener_foreign`；
- reconcile 与 HTTP reload 单飞（single-flight）；
- 不杀/不抢外部占用端口，不自动重建正在被外部占用的 listener。

### 3.4 既有看护常量（保持，不改）

- `_auto_loop` 每 1s 唤醒；`SUPERVISE_INTERVAL_S=5`；
- 核心重启退避 `10..300s`；`CORE_LOG_CHECK_S=60`（日志上限 8MiB，保留尾部 1MiB 到 `.1`）；
- 自动测速失败退避 `30..300s`；`PROBE_STATE_TTL_S=600`；
- IPQ：`IPQ_TTL=48h`、`NODE_IP_TTL=6h`、`IPQ_BUDGET_S=45`、`IPQ_MAX_IPS=40`；出口 IP /
  地理分析独立于 `ipq_enabled`，复用同一 `runtime/ipq.json` 三键；`ipq_enabled=0` 时不查
  ipapi.is/proxycheck/StopForumSpam、不算/不改纯度分。

## 4. 诊断码与“未知 ≠ 正常”

固定语义诊断码列表（实现时按此语义输出；可扩充但不得改变已有含义）：

| 诊断码 | 含义（固定语义） |
| --- | --- |
| `core_down` | 内核不可用/已退出（控制口无应答） |
| `config_missing` | 期望配置/运行配置缺失或无法读取 |
| `reload_failed` | 重载/加载配置失败 |
| `listener_foreign` | 端口被外部服务占用（非本池 listener 应答） |
| `listener_missing` | 期望的 listener 缺失/未建成 |
| `listener_unchecked` | 这一轮没查/判不了（预算用完、内核未应答、unknown），**不是健康** |
| `state_write_failed` | 状态写入/导出失败（dirty/outbox 未清） |
| `state_migration_failed` | 状态迁移/足校验失败（fail-closed） |
| `source_stale` | 来源过期/无法刷新/内容文件缺失或外部修改待显式 reindex |
| `no_candidates` | 策略/分区无候选（保留上次生效集合或保留配置成员） |
| `policy_degraded` | 策略降级（数据不足/无候选/IPQ 未知等，按 degraded 呈现） |
| `ipq_disabled` | IPQ 已关闭（不当作失败） |
| `ipq_no_data` | IPQ 无数据/未知（不当作失败，不冒充成功） |
| （可扩充） | 新诊断码必须区分“未知/未查”与“健康/故障”，同一语义不得复用在多码 |

要求：

- 诊断 issue 带 `severity`、证据时间/年龄、未知态（`unknown`/未查）与脱敏字段；
- **未知/未查 ≠ 正常**：`listener_unchecked`、`listener_unknown`、`ipq_no_data`、样本陈旧等不得
  折算为健康/成功；
- `config` 漂移定义（期望配置 vs 实际可解析配置 或最近 reload 结果）在实现 PR/ADR 写清，
  不造假字段；
- `GET /api/v1/diagnose` 纯读、无副作用、不新增探测；`GET /api/v1/decisions` 返回解释/决策记录（脱敏）。

## 5. 保留期、上限与脱敏

| 数据 | 默认保留 | 清理与测试要求 |
| --- | --- | --- |
| `events` | `14 天` 或 `10,000 行` | 低优先级清理任务 + 上限测试；append-only |
| `decisions` | `30 天` 或 `5,000 行` | 低优先级清理任务 + 上限测试；append-only |
| `probe_samples` | 每节点最近 `200 条` 且最近 `7 天`；总行数上限 `500,000` | 低优先级清理任务 + 上限测试；默认值可调 settings；避免 NAS DB 无界增长 |
| `node_health` | 每个节点一行（当前节点/历史节点按策略清理） | `ipq_json` 可分离或合并；TTL 语义保留 |
| `ip_cache` / `node_ip` | 按 `IPQ_TTL=48h` / `NODE_IP_TTL=6h` 语义过期/复用 | TTL/过期/缺数据测试 |

**脱敏（不得入库/日志，含新增只读端点输出）**：订阅 URL token、`ipq_ipapi_key`、`secret`、
`cf_base`、controller 地址、Host。边界说明：v1 既有 `GET /api/v1/settings` 与
`status.settings.ipq_ipapi_key` 的原样返回契约保持不变；若要脱敏，属 API 契约/安全变更，需主人
批准（见 [`docs/APPROVAL_MATRIX.md`](APPROVAL_MATRIX.md) 第 6 项）。

## 6. 生效条件与审批

- 以上新能力（`diagnose`、`events/decisions`、健康画像、reconcile observe、policy opt-in、
  chain 建议等）按 PR 计划在 M3-1..M3-3 实现。按主人授权（msg_671dde7a8469）：全部阶段完成、
  门禁/契约/场景绿、备份与临时根/复刻目录 round-trip 演练通过、Monorepo 专家独立核验通过后，
  直接推进 M2-6 cutover 与最终 release，不再逐节点等主人审批；M3 保持默认 opt-in（`policy`
  off/shadow、`reconcile` observe、`chain` 手动），无需打开；若要把默认改为 apply/自动动作启用
  另按审批矩阵第 7 项报批；停写/退场/删旧数据另行审批，danger 区不动。
- 在实现前，v1 既有行为/默认值不变；M0-1 只落文档与基线脚本。
- 保留默认值可调 settings；调整任一默认值须更新本表 + [`docs/STATE_MIGRATION_MATRIX.md`](STATE_MIGRATION_MATRIX.md)
  对应测试，并遵守 opt-in 原则。
