# item 203（M0-1）：文档与契约基线（RFC v2.1）

> 分支 `docs/m0-1-contract-baseline`（从 `origin/master` `28b9c07` 切出）。
> 只改文档、ADR、只读基线脚本与必要的 `tests/test_docs.py`；不动运行代码/行为/默认值/生产件，不 tag、不发布。

## 加载记录

mihomopool-dev → pipeline-dev → leader → neat-freak

## 背景与目标

把 RFC v2.1（`/home/xirizhi/.orca/bots/mihomo-pool/scratch/rfc-v2.md` + 任务书
`m0-1-spec.md`）固化为仓库内可核对的单一来源：架构与权威边界、ADR、状态迁移矩阵、
API 契约、审批矩阵、控制面智能默认值、827 例测试映射、16 PR 计划，以及一个零依赖
只读基线复算脚本。基线为 `master` `28b9c07`；本轮不改运行代码、不改默认值、不碰
生产/NAS。

## 基线（改前量过）

- `python3 tools/baseline_stats.py`（在 `28b9c07` 上新增后运行）：
  - `mihomo_mgr.py` 7042 行；`Pool` 方法 214 个；模块级函数 26 个；≥100 行 `Pool` 方法 8 个。
  - `server.py` 1047 行；`/api/v1` 唯一路径 33 条；GET 13 + POST 21 = method+path 34 条；
    共用路径 `/api/v1/settings`。
  - `index.html` 3472 行；`<script>` 4 个；内联 `on*=` 57 处。
  - 测试 827 例：mgr 431、panel_js 106、api 94、listeners_watch 70、docker 69、
    import_convert 15、portpool 14、env 10、controller 9、docs 5、systemd 4。
  - `tests/run_all.py` 顺序加载 11 个测试模块。
- 现有文档：`docs/v2-redesign.md` 是 2026-12-11 已落地的来源/节点/端口重构（历史设计），
  与本轮 RFC v2.1 智能化重构文档分开；本轮在 `docs/ARCHITECTURE.md` 中明确区分。
- 门禁基线（改动前在 `28b9c07` 的 `.venv/bin/python tests/run_all.py` +
  `node tools/ui-audit.mjs` + `node tools/contrast-check.mjs`）：见「结果」节，数字以当轮输出为准，
  不写死进契约文档。

## 基线核对差异（RFC v2.1 vs 代码/自身，记录证据、不擅自改目标）

- **`status.log_health` vs `status.logs`**：RFC §6.1 冻结字段写 `status` 的 `log_health`；当前
  `mihomo_mgr.py::Pool.status()` 实际下发的键是 `logs`（`st["logs"] = self.logs_view()`，内部
  进程态字典名为 `log_health`）。已在 `docs/API_CONTRACT.md` §4 记录；M0-2 快照以实际响应为准，
  若要改名属契约变更需主人批准。
- **16 PR vs 17 行**：RFC 正文/任务书称 16 个 PR，但 §8 表实际列出 17 个编号（M0-1/M0-2、
  M1-1/M1-2、M2-1..M2-6、M3-1..M3-3、M4-1/M4-2、M5-1/M5-2）。`docs/PR_PLAN.md` 按表保留 17 项
  并记录差异，未擅自合并/删减。
- **`/api/v1/auth` 鉴权**：当前路由在 `_authed` 之后（token 错/缺 401），不是公开端点；RFC 表述
  仅把它列为鉴权相关路径。已在 `docs/API_CONTRACT.md` §4 写明。
- **公开下载边界**：`/local-node.yaml`、`/local-merged.yaml` 在鉴权检查前返回（与既有客户端地址
  契约一致）；`/health`、`/`、`/index.html`、`/static/*` 同为登录前可取。已在 API 契约写明。

## 方案

按任务书建议布局落 9 类交付物：

1. `docs/ARCHITECTURE.md`：目标分层、依赖方向、组合根、零 I/O 约束、规模预算、权威边界、
   Command/Effect 与 SQLite 事务模型、失败补偿、进程态/持久态、调度常量与 single-flight，
   并作为所有 M0-1 文档的索引。
2. `docs/adr/0001..0006`：状态权威方案 A、模块边界与组合根、Command/Effect 与 SQLite/补偿、
   迁移/回滚与导出 manifest 崩溃一致性、控制面智能默认值与脱敏、前端 ESM。
3. `docs/STATE_MIGRATION_MATRIX.md`：RFC §1.1 全部文件/来源逐行矩阵 + `legacy-export-manifest.json`
   + 迁移输入形状/round-trip/回滚再升级/特殊语义/`probe_samples` 保留默认。
4. `docs/API_CONTRACT.md`：33 路径 / 34 method+path 全量清单、鉴权边界、请求/响应与错误语义、
   冻结旧字段、只允许加法、需主人批准的契约变更、新增只读端点。
5. `docs/APPROVAL_MATRIX.md`：RFC §9 十项审批矩阵与 `pipeline.conf` danger 对照。
6. `docs/INTELLIGENCE_DEFAULTS.md`：能力开关默认表、健康/策略/自愈参数、诊断码、保留期、脱敏、opt-in。
7. `docs/TEST_PLAN.md`：827 例逐文件映射、关键不可丢用例、五层测试划分、新增测试清单、门禁目标。
8. `docs/PR_PLAN.md`：16 个 PR 的范围/验收/风险/负责环节/审批 gate。
9. `tools/baseline_stats.py` + `tests/test_docs.py` 轻量断言。

取舍：

- 文档文件名按任务书建议命名，不再合并；`docs/ARCHITECTURE.md` 顶部给出索引，README 加一行指路
  （与 `docs/v2-redesign.md` 历史文档明确区分）。
- 基线脚本用 stdlib `ast`/`re`/`glob`，只读、无时间戳/绝对路径，输出确定性；不复用 RFC 里的旧数字。
- `test_docs.py` 只加文档存在性、脚本可运行且确定性、文档内相对链接可达三类轻量断言；
  不改既有 5 条断言，不触碰面板/行为测试。

## todo

- [x] **新建 `tools/baseline_stats.py`**：复算 RFC 要求的全部基线数字、确定性输出、只读零依赖。
- [x] **写 `docs/ARCHITECTURE.md`**：分层/依赖/组合根/import 禁令/规模预算/权威边界/Command-Effect/
      SQLite 并发/失败补偿/进程态与持久态/调度常量与 single-flight，并索引其余文档。
- [x] **写 `docs/adr/0001..0006`**：六个 ADR 覆盖 RFC 要求，且与 ARCHITECTURE/矩阵/契约一致。
- [x] **写 `docs/STATE_MIGRATION_MATRIX.md`**：RFC §1.1 全部行 + manifest + 输入形状/round-trip/
      回滚再升级/特殊语义/保留默认。
- [x] **写 `docs/API_CONTRACT.md`**：33 路径 / 34 method+path、鉴权、请求/响应/错误、冻结字段、
      加法原则、需批准变更、新增只读端点。
- [x] **写 `docs/APPROVAL_MATRIX.md`**：§9 十项 + `pipeline.conf` danger 对照。
- [x] **写 `docs/INTELLIGENCE_DEFAULTS.md`**：§5 能力开关/参数默认/诊断码/保留期/opt-in/脱敏。
- [x] **写 `docs/TEST_PLAN.md`**：827 例逐文件映射、关键不可丢用例、五层划分、新增测试、门禁目标。
- [x] **写 `docs/PR_PLAN.md`**：16 PR 表与审批 gate、可逆与金丝雀护栏。
- [x] **`README.md` 指路**：让 M0-1 文档可发现，并写清与 `docs/v2-redesign.md` 的区别。
- [x] **`tests/test_docs.py` 轻量断言**：文档齐全、基线脚本可运行且确定性、文档链接完整。
- [x] **收尾与门禁**：`neat-freak` 对齐文档/工作区残留；三条门禁现跑全绿 0 skip；提交推送分支并开 PR。

## 验收

- 文档与 RFC v2.1 一致；基线数字来自当前 `28b9c07` 上 `tools/baseline_stats.py` 的输出。
- 只改文档、ADR、基线脚本与 `tests/test_docs.py`；无运行代码/行为/默认值/生产件变更；不碰危险区。
- 保留现有测试；三条门禁现跑全绿、0 skip；PR 已开、head SHA 与回执一致。

## 结果

- 改动文件：新增 `docs/ARCHITECTURE.md`、`docs/adr/0001..0006`、`docs/STATE_MIGRATION_MATRIX.md`、
  `docs/API_CONTRACT.md`、`docs/APPROVAL_MATRIX.md`、`docs/INTELLIGENCE_DEFAULTS.md`、
  `docs/TEST_PLAN.md`、`docs/PR_PLAN.md`、`tools/baseline_stats.py`、本计划；
  更新 `README.md`（文档指路）与 `tests/test_docs.py`（新增 3 条轻量文档守卫，既有 5 条保留）。
- 基线复算（`python3 tools/baseline_stats.py`，当前工作树）：`mihomo_mgr.py` 7042 行 / `Pool`
  214 方法 / 模块函数 26 / ≥100 行方法 8；`server.py` 1047 行 / 33 路径 / 34 method+path
  （13 GET + 21 POST）；`index.html` 3472 行 / 4 `<script>` / 57 `on*=`；测试 830（RFC 基线 827 +
  M0-1 新增 3 条）；`run_all.py` 11 模块。
- 门禁（最终现跑）：`tests/run_all.py` **830/830 passed, 0 skipped**（exit 0）；
  `ui-audit` **52 pass / 0 warn / 0 fail · 14 项检查域**（OK）；`contrast-check` **42/42 过
  4.5:1**（exit 0）；三条一起耗时约 **62.5s**（最终现跑参考机）。
- 新增/更新测试：`tests/test_docs.py` 新增 `TestRefactorDocs` 3 条（文档齐全且从 ARCHITECTURE
  可发现；`tools/baseline_stats.py` 可运行且两次输出逐字节一致；文档相对链接可达），不删/不改
  既有断言。
- 审批/危险区：未触及。只改文档/ADR/基线脚本/文档测试，无运行代码/行为/默认值变更；未动
  `runtime/`/`configs/`/`deploy/`/`pipeline.conf`/`bin/`/`.env`；未 tag/未发布/未碰生产或 NAS。
- RFC 偏差已记录（见上「基线核对差异」节与 API 契约 §4），未擅自改目标或运行代码。
- 回滚方式：本分支/PR 为可逆文档提交，`git revert <commit>` 即可恢复；不影响运行时与生产。
- PR：<https://github.com/guicaiyue/mihomo-pool/pull/132>（分支 `docs/m0-1-contract-baseline`，
  base `master` `28b9c07`；最终 head 见 PR 当前提交与交接事件）。
