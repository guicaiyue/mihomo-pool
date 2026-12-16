# ADR 0002：模块边界、组合根与 import 无副作用

- 状态：已采纳（RFC v2.1，2026-12-16；M0-1 落文档）
- 关联：[`docs/ARCHITECTURE.md`](../ARCHITECTURE.md)、[`docs/TEST_PLAN.md`](../TEST_PLAN.md)

## 背景

当前实现集中在 `mihomo_mgr.py`（7042 行，`Pool` 214 个方法、8 个 ≥100 行方法）与 `server.py`
（1047 行）。`server.py` 在 import 期调用 `load_env()`、执行 `panel_version()`（`git`）、构造
模块级 `POOL = Pool(...)`（建目录、读写 `runtime/local.json` 等）；`tests/run_all.py` 因此不得不用
`runtime/.run-all-import.lock` 串行化 import。业务逻辑、IO、HTTP 路由耦合导致测试需要假池子/真实
`runtime/`，也无法做架构守卫。

## 决定

1. **目标包结构**：

```text
mihomo_pool/{domain,app,adapters/{store,mihomo,sources,probe,web},runtime}
```

   - `domain`：纯逻辑，零文件/网络/线程/环境/直接时钟（时钟注入）。
   - `app`：命令/查询/调度/诊断/组合与事务边界、失败补偿。
   - `adapters`：具体 IO（SQLite store、mihomo 控制口/进程、来源读写/转换、探测、web 薄路由）。
   - `runtime`：唯一装配入口。
2. **依赖方向**：`domain` ← `app` ← `adapters`/`web`；`runtime` 是组合根，可依赖全部。`domain`
   不得反向依赖外层，`web` 不直接操作 store/内核。
3. **组合根**：引入 `create_app(config)`、handler factory（如 `make_handler(app, config)`，
   去掉模块级 `POOL`）、`make_server(app, config)`（含生命周期/关停）。`server.py` 保持薄入口，
   `python3 server.py` 启动命令不变，`start.sh`/`Dockerfile` 不改。
4. **import 无副作用（硬约束）**：任何模块 import 时不得建目录、读写文件、建 DB 连接/联网、
   起线程/进程、读取 `.env` 或环境、执行 git/subprocess、注册全局后台线程；禁止模块级单例。
   配置/存储/线程必须由 `create_app` 或显式调用参数注入。
5. **纯领域抽取**：config/phase、entry plan、country zone、评分/可用性、格式/视图模型等抽到
   `domain`，旧 `Pool` 委托新实现并用旧/新差分测试锁定行为；`domain` 用假时钟/无 IO 单测。
6. **规模预算**：模块 ≤1000 行、新增函数 ≤80 行；例外登记在 `docs/ARCHITECTURE.md`，含退出计划。
7. **架构守卫测试（M0-2 起）**：依赖 DAG、import 副作用、`domain` 无 IO/环境/直接时钟、模块/
   函数规模、无内联 handler（前端）、单入口；旧代码删除后保留删除守卫。

## 当前基线与迁移顺序

现状违反点及归属见 `docs/ARCHITECTURE.md` §1.3。迁移按 PR 计划分步推进：
M0-2 加守卫骨架；M1-1 包骨架/组合根/去 import 副作用（必要时拆两 PR）；M1-2 纯领域抽取与差分；
M2-1..M2-5 拆 store/adapters/scheduler；M4-1 前端 ESM 拆分；M5-1 删旧实现并保留守卫；
M5-2 收口文档/skill/性能。每个 PR 都须保持契约快照与门禁绿。

## 后果

- 测试不再依赖真实 `runtime/` 或 import 锁；可用 `tempfile.TemporaryDirectory` 独立根并行。
- 短期代码量/间接层增加，但换来可测性与边界可守卫；金丝雀替换策略下新旧并行、逐阶段绿色切换，
  不做孤立分支大重写。
- 改动入口/部署件仍属需主人批准范围（见 [`docs/APPROVAL_MATRIX.md`](../APPROVAL_MATRIX.md)）。
