# item 204（M0-2 补丁）：修端口序抖动 + 同步 17 PR / 授权 gate 口径

> 分支 `fix/m0-2-flake-docs`（从 `origin/master` `ddef0e5` 切出，M0-2 已合入）。
> 只改测试断言（`tests/test_mgr.py`）与文档（README/docs/plan）；不改生产代码/行为/默认值/依赖/
> 部署件，不碰生产/NAS/危险区，不 tag。

## 加载记录

mihomopool-dev → pipeline-dev → leader → neat-freak

## 背景与目标

M0-2（PR #133 / merge `ddef0e5`）在干净 clone 验收时发现一条既有顺序抖动：`listeners_view()`
的 `_entry_plan()` 按端口升序生成，`TestListenersSweep.test_our_own_listener_is_ok_and_someone_elses_is_a_problem`
却按传入顺序断言 `problems == [foreign_port, none_port]`；当随机分配的 `foreign_port > none_port`
时红。同时 Monorepo 专家确认的 17 PR 口径与主人授权 gate 更新（msg_671dde7a8469）未随 PR #133 落库。

本轮补丁：

1. 修测试顺序假设，断言按端口查找/集合比较，不弱化反而更严；检查同族测试的顺序假设。
2. 同步 16 → 17 PR 口径与授权 gate 文档；新增本 plan。

## 基线（改前实测）

- 基线提交：`master` `ddef0e539804c50db3a63e64aa075fe22b63f9fe`（PR #133 已合并）。
- 复现（干净 clone `ddef0e5`，软链 `.venv` 与 `bin/mihomo` 后运行单测）：
  `TestListenersSweep.test_our_own_listener_is_ok_and_someone_elses_is_a_problem` 在
  `foreign_port > none_port` 时红：`problems` 端口实际为 `[20299, 20200]` 而断言期望
  `[20200, 20299]`，且 `res["problems"][0]["note"]` 假定 foreign 在第一位。
- 根因：测试依赖「先占的口号小于后占的口号」；`portpool` 按 checkout 路径哈希起点在段内环形
  分配，路径不同/接近段尾时顺序会反转。生产 `listeners_view()` 的 `problems` 按端口升序，
  行为正确，是测试假设错误。
- 同族排查：`TestListenersSweep` 其余 `problems`/`listener_unknown`/`unchecked` 断言均为单项
  或按灌入顺序回放；`TestPortOccupancy` 的 `listener_problems` 多用 dict 比较或单项断言。
  未发现其他依赖随机端口先后顺序的列表断言。

## 方案

- `tests/test_mgr.py`：该测试改为断言 `len(res["problems"]) == 2`、端口集合等于
  `{foreign_port, none_port}`，并按键找行分别断言 foreign 行 `state == foreign` 且 note 含
  「别人的服务」、none 行 `state == none` 且 note 含「没有任何进程在监听」。语义比原断言更强，
  不依赖 `problems[0]`。
- 文档口径：按 Monorepo 专家确认与主人授权，同步 `README.md`、`docs/PR_PLAN.md`、
  `docs/APPROVAL_MATRIX.md`、`docs/STATE_MIGRATION_MATRIX.md`、`docs/adr/0004-migration-rollback.md`、
  `docs/ARCHITECTURE.md`、`docs/API_CONTRACT.md` 与新增本 plan；历史文件
  `docs/plan/m0-1-docs-contract-baseline.md` 保留原貌。
- 不改 `tests/fixtures/*` 快照、不改 `test_docs`/`test_architecture` 既有引用。

## todo

- [x] 修 `tests/test_mgr.py:5702` 端口顺序假设为按端口集合/查行断言，不弱化；
- [x] 排查 `TestListenersSweep`/`TestPortOccupancy` 同族顺序假设并记录；
- [x] 同步 17 PR 口径（README/PR_PLAN/ARCHITECTURE）与授权 gate（PR_PLAN/APPROVAL_MATRIX/
      STATE_MIGRATION_MATRIX/ADR 0004）；
- [x] 在 `docs/API_CONTRACT.md` §4 记录冻结口径确认；
- [x] 反向/循环验证：两种端口顺序都过 + 至少 20 次循环 + 全门禁至少两遍全绿 0 skip；
- [x] 收尾：neat-freak 对齐、提交推送 origin、开 PR、交棒 `mihomopool.check`。

## 验收

- 只改 `tests/test_mgr.py` 测试断言与 README/docs/plan；无生产代码/行为/默认值/快照变更；
  未触危险区/生产/NAS；不 tag。
- 三条门禁现跑全绿 0 skip：`tests/run_all.py`（854 用例）、`ui-audit`、`contrast-check`；
  抖动测试重复运行不再随机红。
- 从 `origin/master` `ddef0e5` 切分支；只推 `origin`，不推 `master`/不碰 `upstream`。

## 结果

- 改动文件：`tests/test_mgr.py`（仅
  `TestListenersSweep.test_our_own_listener_is_ok_and_someone_elses_is_a_problem` 的断言：
  `len(problems)==2`、端口集合 `{foreign_port, none_port}`、按端口取行断言 foreign 的
  `state/note` 与 none 的 `state/note`；不再假定 `problems[0]` 是 foreign）；文档
  `README.md`、`docs/PR_PLAN.md`、`docs/APPROVAL_MATRIX.md`、`docs/STATE_MIGRATION_MATRIX.md`、
  `docs/adr/0004-migration-rollback.md`、`docs/adr/0005-control-plane.md`、
  `docs/INTELLIGENCE_DEFAULTS.md`、`docs/ARCHITECTURE.md`、`docs/API_CONTRACT.md` 与新增本 plan。
  未改生产代码/行为/默认值/快照/依赖/部署件/`pipeline.conf`/CI，不碰 NAS/生产，不 tag。
- 抖动修复证据：
  - 复现（干净 clone `ddef0e5`，路径哈希使段内偏移为 98，端口按环形分配）：
    `use port=20698`（own）、`20699`（foreign）、`20600`（none）；旧测试红：
    `Lists differ: [20600, 20699] != [20699, 20600]`。
  - 修复后在同一个反向顺序 clone 上跑该测试 5 次：`OK` ×5（`foreign=20699 > none=20600`）。
  - 修复后在当前检出（正常顺序）循环运行该测试 20 次：20/20 `OK`。
- 门禁（最终现跑，2026-12-17）：
  - `.venv/bin/python tests/run_all.py`：**854/854 passed, 0 skipped**（`Ran 854 tests in 66.579s`, `OK`）；
  - `node tools/ui-audit.mjs`：**52 pass / 0 warn / 0 fail · 14 项检查域**（`ui-audit: OK`）；
  - `node tools/contrast-check.mjs`：**42/42 过 4.5:1**；
  - 三条一起 `real 1m6.762s`，exit 0；完整连跑第二遍同为 854/854、52 pass、42/42、exit 0
    （`real 1m6.952s`）。
- 文档改动摘要：
  - 17 PR 口径：`README.md`、`docs/PR_PLAN.md`（标题/表头/intro/工作量 17 轮）、
    `docs/ARCHITECTURE.md` 索引改为 17，并保留“RFC 正文 16 为笔误、按 §8 表 17 项为准”；
    `docs/plan/m0-1-docs-contract-baseline.md` 历史记录保留原貌。
  - 授权 gate：`docs/PR_PLAN.md`、`docs/APPROVAL_MATRIX.md`、`docs/STATE_MIGRATION_MATRIX.md`
    §4/§6、`docs/adr/0004-migration-rollback.md`、`docs/adr/0005-control-plane.md`、
    `docs/INTELLIGENCE_DEFAULTS.md` §6 同步为大白话口径：全部阶段完成、门禁/契约/场景绿、备份与
    临时根/复刻目录 round-trip 演练通过、Monorepo 专家独立核验通过后，直接推进 M2-6 cutover 与
    最终 release，不再逐节点等主人审批；M2-6 仍需备份/演练/迁移回滚验证（失败 fail-closed 立即
    报），发布前 release 计划与最终证据发专家确认；M3 默认 opt-in 无需打开；`legacy_export` 保留
    写穿至少一个稳定观察周期、不删旧状态数据；停写/退场/删旧数据仍需另行审批；danger 区不动；
    校验失败/偏离 RFC 仍 fail-closed 停下报。
  - `docs/API_CONTRACT.md` §4 增加 Monorepo 专家 2026-12-17 口径确认（`status.logs` 冻结、
    `/api/v1/auth` 在 `_authed` 后、公开下载/静态边界按实际）。
  - `docs/ARCHITECTURE.md` 索引加入本 plan。
- 审批/危险区：未触及。只改测试断言与文档；未动 `runtime/`/`configs/`/`bin/`/`.env`/`deploy/`/
  `pipeline.conf`/生产或 NAS；不 tag、不发布。
- 回滚方式：本分支/PR 为可逆测试与文档提交，`git revert <commit>` 即可恢复；不影响运行时与生产。
- PR：<https://github.com/guicaiyue/mihomo-pool/pull/134>（分支 `fix/m0-2-flake-docs`，
  base `master` `ddef0e5`）。
