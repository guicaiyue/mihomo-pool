# item 204（M0-2）：契约快照与架构护栏（RFC v2.1）

> 分支 `test/m0-2-contract-guards`（从 `origin/master` `ebb6821` 切出，M0-1 已合入）。
> 只加测试、测试夹具、测试运行接入与必要的测试文档；不改生产代码/行为/默认值/依赖/部署件，不碰生产/NAS，不 tag。

## 加载记录

mihomopool-dev → pipeline-dev → leader → neat-freak

## 背景与目标

按 RFC v2.1 与任务书 `/home/xirizhi/.orca/bots/mihomo-pool/scratch/m0-2-spec.md`，给后续 M1/M2 重构建立可执行的护栏：

1. **API 契约快照**：用现有 `server.Handler` + 复用/扩展 `tests/test_api.py::FakePool` 的测试夹具 + 临时根目录，冻结 33 个 `/api/v1` 唯一路径 / 34 个 method+path 的关键成功响应形状、关键失败码与 `PoolError→409 / ValueError→400 / 其他→500` 映射、鉴权边界（空 token 放行、设置 token 后所有 `/api/*` 含 `/api/v1/auth` 401、正确 token 通过）、登录前公开下载/静态路径与 MIME/缓存/穿越 404。快照只冻结字段存在性与类型（不锁时间戳/随机值/绝对路径/真实 token），新增响应字段不令快照失败；缺失/改型会失败。
2. **路由清单守卫**：AST 解析 `server.py` 的 `do_GET/_route_get/do_POST/_route_post`，断言唯一路径 33、method+path 34、GET 13、POST 21，并与快照路由清单逐项比对（多/少哪个端点直接报出），同时与 `docs/API_CONTRACT.md` §3 路由表逐项对照。
3. **状态文件清单守卫**：冻结旧状态/内容/派生/遗留/运行期/过渡痕迹文件清单（与 `docs/STATE_MIGRATION_MATRIX.md` 对齐，含 M2 计划中的 `runtime/legacy-export-manifest.json` 与 `runtime/state.sqlite3`），守卫代码中状态文件常量集合与快照一致、文档矩阵包含这些名字；不依赖本机真实 `runtime/` 文件存在。
4. **架构测试骨架**：新增 `tests/test_architecture.py`，先建立当前可通过的骨架/活动守卫：未来 `mihomo_pool/` 包存在即强制（模块 ≤1000 行、新函数 ≤80 行、`domain` 无 I/O/环境/直接时钟、import 无副作用、依赖方向），当前不存在时通过并明确断言点；同时做立即可用的只读守卫：路由数/方法数、`tools/baseline_stats.py` 可运行且确定性（复用 M0-1 文档测试不重复）、旧状态文件名快照、`pipeline.conf` gate 仍为三条命令且未放宽、`tests/run_all.py` 仍让 SKIP 失败、旧大文件基线快照（不冻结成永久上限）。
5. **可红可绿证据**：对契约快照、路由守卫、状态清单/架构守卫分别做一次临时改坏验证并记录输出摘要，恢复后全绿；保留现有 830 条测试与断言，不删/不弱化；三条门禁现跑全绿 0 skip。

## 基线（改前实测）

- `python3 tools/baseline_stats.py`：`mihomo_mgr.py` 7042 行 / `Pool` 214 方法 / 模块函数 26 / ≥100 行方法 8；
  `server.py` 1047 行 / 唯一 `/api/v1` 路径 33 / GET 13 / POST 21 / method+path 34（共用 `/api/v1/settings`）；
  `index.html` 3472 行 / 4 个 `<script>` / 57 处内联 `on*=`；
  `tests/test_*.py` 合计 `def test_` 830 条（test_docs 8），`tests/run_all.py` 加载 11 个模块。
- 现状核对偏差：`docs/API_CONTRACT.md` §4 已记录 RFC 的 `log_health` 与当前实际 `status.logs` 命名偏差；M0-2 按当前实际 `logs` 冻结。其他发现若与文档不一致，按实际行为冻结并记录在下方「偏差记录」。

## 方案

- `tests/test_contract.py`：复用 `test_api.FakePool` 子类补齐 `/local`、来源/链式/历史等夹具；进程内 `ThreadingHTTPServer` + 临时根目录（`index.html`/`static/`/`configs/history/`），真实走 `server.Handler`。快照文件 `tests/fixtures/api_contract_snapshot.json` 记录每个路由/失败场景的期望状态与字段形状树（dict 必须含快照里的键，允许额外新键；list 记录首个元素形状；null 字段只断言键存在；标量断言类型）。公网/外部 URL 请求用 `unittest.mock` 打桩，不访问外网/NAS。
- `tests/test_architecture.py`：路由 AST 守卫 + 状态文件清单守卫 + 架构骨架 + `pipeline.conf`/`run_all.py`/`baseline_stats.py` 只读守卫。状态快照 `tests/fixtures/state_files_snapshot.json`；代码文件名常量从 `mihomo_mgr.py`/`server.py`（未来含 `mihomo_pool/**/*.py`）AST 采集精确字符串常量并与快照比对；文档矩阵断言每个名字都出现。
- `tests/run_all.py`：在 `modules` 列表接入 `test_contract`、`test_architecture`（顺序加载，保持 SKIP 失败语义不变）。
- 文档：新增本计划；更新 `docs/API_CONTRACT.md` 记录 M0-2 快照落点/偏差（不改契约目标）；更新 `docs/TEST_PLAN.md` 模块/当前测试数说明；必要时更新 `docs/ARCHITECTURE.md` 测试守卫落点。不改 README 部署命令、不改生产代码/默认值/生产件。

取舍：
- 快照用「形状树子集匹配」而非整份 JSON 全等：满足「只增不改」演进，旧字段缺失/改型会红，新增字段不无故失败；快照文件本身是唯一显式更新入口。
- 契约夹具复用 `FakePool` 而不起真内核/真生产服务；`/local-merged.yaml`、`import_url`、`sources/refresh` 的外部拉取用假响应注入，保证稳定快速且覆盖成功/失败分支。
- 旧 `mihomo_mgr.py` 行数只记基线快照（`state_files_snapshot.json` 或架构测试常量），规模预算只对未来 `mihomo_pool/` 包强制，避免冻结大文件上限阻碍 M1/M2。

## todo

- [x] **写 `tests/test_contract.py` 与 `tests/fixtures/api_contract_snapshot.json`**：覆盖 34 method+path 成功响应形状、53 个关键失败场景（400/409/500/401/404）、鉴权边界、公开/静态路径（MIME/缓存/穿越/不存在）与 `/local-merged.yaml` 边界。
- [x] **写 `tests/test_architecture.py` 与 `tests/fixtures/state_files_snapshot.json`**：路由清单守卫（33/34/13/21 + 与快照和 API_CONTRACT §3 逐项对照）、状态文件清单守卫（代码常量集合 + 文档矩阵包含）、未来 `mihomo_pool/` 架构骨架（含模块/函数规模、domain 纯度、依赖方向、静态+子进程 import 无副作用）、`pipeline.conf` gate/SKIP 只读守卫。
- [x] **接入 `tests/run_all.py`**：加入 `test_contract`、`test_architecture` 模块，保持既有 830 断言与 SKIP 失败语义不弱化；当前 854 条。
- [x] **同步文档**：更新 `docs/API_CONTRACT.md`、`docs/TEST_PLAN.md`、`docs/ARCHITECTURE.md` 记录快照落点、当前测试模块数与状态守护；记录文档与现行为偏差（见下）。
- [x] **反向验证**：已对契约快照、路由守卫、状态文件常量、未来包骨架分别制造失败并恢复，记录见「反向验证」节。
- [x] **收尾与门禁**：`neat-freak` 对齐文档/工作区残留；三条门禁现跑全绿 0 skip；提交推送分支开 PR。

## 验收

- 契约快照覆盖每条路由的关键成功字段与关键失败码，稳定可通过且能红能绿；旧字段只增不改。
- 路由守卫失败信息能指出多/少哪个端点；能发现新增/删改路由。
- 状态文件清单守卫不依赖真实 runtime 文件，代码/文档新增或遗漏状态文件名时会失败。
- 架构骨架当前全绿且不使用 skip；未来 `mihomo_pool/` 出现即强制规模/依赖/无 I/O 预算。
- 现有 830 条测试保留不删不弱化，新增测试接入 `tests/run_all.py`；三条门禁现跑全绿 0 skip。
- 不触碰生产/NAS/危险区；不 tag、不发布。

## 结果

- 改动文件：新增 `tests/test_contract.py`（8 条）、`tests/test_architecture.py`（16 条）、
  `tests/fixtures/api_contract_snapshot.json`、`tests/fixtures/state_files_snapshot.json`、本计划；
  更新 `tests/run_all.py`（11 → 13 模块）、`docs/API_CONTRACT.md`、`docs/ARCHITECTURE.md`、
  `docs/TEST_PLAN.md`。未改生产代码/默认值/依赖/部署件/CI，不碰 NAS/生产，不 tag。
- 新增测试：`test_contract` 8 条（覆盖 34 method+path 成功形状 + 53 个失败场景 + 5 个公开路径 +
  6 个静态文件 + 4 个静态 404 + 鉴权边界）；`test_architecture` 16 条（路由清单、状态文件清单、
  gate/SKIP 只读守卫、未来包规模/依赖/domain/import 守卫）。
- 门禁（最终现跑，2026-12-17）：
  - `.venv/bin/python tests/run_all.py`：**854/854 passed, 0 skipped**（`Ran 854 tests in 64.609s`, `OK`）；
  - `node tools/ui-audit.mjs`：**52 pass / 0 warn / 0 fail · 14 项检查域**（OK）；
  - `node tools/contrast-check.mjs`：**42/42 过 4.5:1**；
  - 三条一起 `real 1m4.787s`，exit 0。
- 反向验证（均恢复后复跑绿）：
  - 契约快照：把 `tests/fixtures/api_contract_snapshot.json` 中
    `GET /api/v1/status.body.status.runtime_ok` 期望从 `"bool"` 改成 `"str"`，测试红：
    `AssertionError: True is not an instance of <class 'str'> : GET /api/v1/status.status.runtime_ok 应为 str，实际 True`；
    恢复后 `OK`（1 test）。
  - 路由守卫：临时在 `server.py::_route_get` 加 `if path == "/api/v1/__probe__"`，`TestRouteManifestGuard`
    3 条全红：路由数 `33 != 34`、与 API_CONTRACT 不一致「多出: GET /api/v1/__probe__」、与契约快照不一致
    「多出: GET /api/v1/__probe__」；恢复后 3 tests `OK`，`git diff --quiet -- server.py` 通过。
  - 状态文件名守护：临时在 `server.py` 加 `PROBE_LEGACY_STATE = "probe_legacy_state.json"`，
    `TestStateFileManifestGuard` 红：`代码里新增了文件名常量: probe_legacy_state.json（若为状态/内容/派生/遗留文件，请同步更新 docs/STATE_MIGRATION_MATRIX.md 与此快照）`；
    恢复后 5 tests `OK`。
  - 未来包骨架：临时建 `mihomo_pool/domain/bad.py`（`import os` + 顶层 `open()` + 87 行函数），
    `TestFuturePackageArchitectureSkeleton` 4 条红（未知分层、domain 不得 import os、模块级副作用、
    函数 87 > 80 行）；另用合法最小包（`domain/pure.py` + `app/service.py`）验证 6 条全绿；
    删除临时 `mihomo_pool/` 后当前包不存在场景全绿（不使用 skip）。
- 现状/文档偏差记录（未改生产代码、未改契约目标；已写入 `docs/API_CONTRACT.md` §4）：
  - `GET /api/v1/portentries` 条目视图实际含 `bind_note`、不含 `listen_note`（`listen_note` 在 zones 行）；
  - `POST /api/v1/nodes/bulk` 对假值非数组 `nodes`（`""`/`{}`/`0`）因 `or []` 走 409；
    真值非数组才 400（快照同时冻结两种实际行为）；
  - `GET /api/v1/listeners` 的 `unchecked`/`listener_unknown` 是端口号数组，`problems` 是 listener 对象数组；
  - `GET /api/v1/chains/suggest` 实际额外带 `max_ms/delays_ts/delays_age_s`（加法字段）。
- 审批/危险区：未触及。只改测试/测试夹具/测试运行接入/测试文档，未动 `runtime/`/`configs/`/`bin/`/
  `.env`/`deploy/`/`pipeline.conf`/生产或 NAS；不 tag/不发布。
- 回滚方式：本分支/PR 为可逆测试与文档提交，`git revert <commit>` 即可恢复；不影响运行时与生产。
- PR：<https://github.com/guicaiyue/mihomo-pool/pull/133>（分支 `test/m0-2-contract-guards`，
  base `master` `ebb6821`）。
