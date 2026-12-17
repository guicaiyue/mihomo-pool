# item 219（RFC M1-1）：组合根与去 import 副作用

> 分支 `refactor/m1-1-composition-root`（PR #148，从 `origin/master` `9722daa` 切出，含 postcheck 合并提交）；
> 实现提交 `c8b3a00191b6ce4a6fadc98a5c68279d745c60d7`（本计划文档随后续文档提交更新，最终 head 见 PR/回执）。
> 只做 RFC M1-1：包骨架 + 组合根 + 去 import 副作用 + `POOL` 显式注入 + `server.py` 变薄 +
> 测试迁移/去 import flock。不做 M1-2 领域抽取/差分，不做 M2 Store/迁移，不改 API 行为/契约/
> 默认值/端口/路由/部署件，不 tag/不发布，不碰生产/NAS/危险区。

## 加载记录

mihomopool-dev → pipeline-dev → leader → neat-freak

## 基线（改前实测）

- HEAD = `9722daaa86b973d240703096fe59b1068c0574b0`（`merge: fix/item-228-scoped-delay-visibility`）。
- `python3 tools/baseline_stats.py`：`server.py` 1168 行 / `mihomo_mgr.py` 9800 行；
  `/api/v1` 唯一路径 35、GET 13、POST 23、method+path 36（`/api/v1/settings` 共用）；
  `tests/test_*.py` 合计 `def test_` 992 条，`tests/run_all.py` 加载 15 个模块。
- 既有架构守卫：`tests/test_architecture.py` 已为未来 `mihomo_pool/` 包预置层名
  `domain/app/adapters/web/runtime`、模块 ≤1000 行、函数 ≤80 行、domain 纯度、依赖方向、
  模块级副作用 AST 守卫与子进程 import 全模块检查；M1-1 包一出现即生效。

## 开工前影响面清单（grep/AST/调用图实测）

### 1. `server.py` import 期顶层副作用

- 顶层执行：`load_env()` 读根目录 `.env` 并扫描 `os.environ` 的 `MPOOL_*`；由 `ENV` 派生
  `ROOT/ENV/HOST/PORT/TOKEN/CONTROLLER/PORT_RANGE/BIN/SUBCONVERTER/CONVERT_TIMEOUT`；
  `_LOCAL_CONVERT_OPENER = urllib.request.build_opener(...)`；`PANEL_VERSION = panel_version()`
  会执行 `git`/`subprocess` 或读 `index.html` mtime；`POOL = mgr_mod.Pool(...)` 构造真实池
  （`Pool.__init__` 建 `runtime/`、`configs/` 等目录、读写 secret/local/settings 等状态）；
  `POOL.source_fetcher = _fetch_source_for_pool`；`PUBLIC_IP_CACHE` 模块字典。
- `main()`：启动 `startup` 线程（`POOL.startup()` + `ensure_singbox()`）、调用
  `POOL.ensure_source_scheduler()`、启动 `localnode` 线程（`save_local_node_file`），构造
  `ThreadingHTTPServer((HOST, PORT), Handler)` 并 `serve_forever()`；无信号处理；
  无 CLI 参数处理（`python3 server.py --help` 旧行为 = 忽略参数直接启动）。

### 2. `mihomo_mgr.py` `Pool.__init__` 与模块级行为

- `Pool.__init__` 仍隐式 `os.makedirs(cfg_dir/hist_dir/runtime_dir/sources_dir)`、`_load_settings`、
  `_load_secret`（缺 secret 会写盘）、`_load_local`（缺 local 会写盘）、`_load_port_range`、
  `_load_port_entries`、`_load_last_delays` 等；本轮不改 `Pool` 构造/store 行为（M2 Store 迁移
  范围），只在组合根中显式构造并用临时根/FakePool 测试隔离真实 `runtime/`；plan 与守卫明确
  「import 路径不构造 Pool」；`mihomo_mgr.py` 模块级只定义常量/函数/类，无 import 期写盘或起线程
  （基线测试子进程验证）。
- 后台线程/子进程由 `Pool` 方法显式启动：`startup()`、`ensure_source_scheduler()`（`source-cron`）、
  `_ensure_autotest()`（`autotest`）、`ensure_singbox()`/`stop_singbox()`；生命周期由 runtime
  显式 start/stop 接管，构造 handler/server 不自动启动。

### 3. Handler 内全局依赖调用点

- `ROOT`：`_static` 静态目录、`/` `/index.html` 读 index、`save_local_node_file` 写
  `configs/local-node.yaml`。
- `ENV/TOKEN`：`_authed` 读 `TOKEN`、`auth_state()` 读 `TOKEN`（`/api/v1/auth`、status 的 auth）、
  `origin_url` 回退 `PORT`。
- `MAX_IMPORT_BYTES`：`_body`、`/local-merged.yaml` 拉取上限、转换器输出上限、`_fetch_source_for_pool`。
- `SUBCONVERTER/CONVERT_TIMEOUT`：`_convert_or_explain`、`_open_converter`。
- `POOL`：`_learn`、全部 `/api/v1/*` 只读/写路由、`/health`、`/local-node.yaml`、
  `/local-merged.yaml`、`save_local_node_file`、`_pool_import_and_reload`、`refresh_url_sources`
  回落循环、`main()` 启动与日志。
- `PUBLIC_IP_CACHE`/`public_ip`/`public_ip_info`：`local_view`、`/local-node.yaml`、
  `/local-merged.yaml`。
- `PANEL_VERSION`：`/api/v1/status`。
- 其余纯 helper：`auth_state`、`query_flag`、`origin_url`、`announce_host`、`vmess_link`、
  `_converter_is_local`、`_clean_detail`、`_scrub`、`_output_kind`、`_convert_hint`、`local_view`。

### 4. 测试依赖

- import `server` 的 6 个模块：`test_api`、`test_contract`、`test_env`、`test_import_convert`、
  `test_listeners_watch`（2 处局部 import 起真 Handler）、`test_panel_js`（`auth_state` 对齐）。
- `srv.POOL` 60 处（`test_api` 多数 + `test_contract`/`test_import_convert`/`test_listeners_watch`）；
  `srv.TOKEN`/`srv.SUBCONVERTER`/`srv.ROOT`/`srv.MAX_IMPORT_BYTES`/`srv.CONVERT_TIMEOUT`；
  `srv.Handler` 7 处；`srv.PUBLIC_IP_CACHE`/`srv.time`/`srv.local_view`/`srv.public_ip`/
  `srv.public_ip_info`/`srv.panel_version`/`srv.subprocess`/`srv.urllib`/`_convert_*` 在
  `test_api`/`test_contract`/`test_import_convert`/`test_listeners_watch`。
- `test_env` 直接改 `server.ROOT`/`server.ENV` 并调 `server.load_env()`；正则检查
  `ENV.get("MPOOL_CONTROLLER") or "127.0.0.1:9095"` 在 `server.py`。
- `test_contract` 用 `srv.ROOT` 指向临时根（index/static/configs/history）、patch
  `srv.urllib.request.urlopen`、`srv.public_ip`/`public_ip_info`、`srv.POOL`。
- 源码扫描：`test_architecture.collect_routes()` 只 AST 解析 `server.py`；`test_docs._routes()`
  正则扫 `server.py`；`test_panel_js` 3 处读 `server.py` 断言字面片段（`ipq_health`、`getattr(res, "ipq", None)`、
  `if path == "/api/v1/local":`、`def save_local_node_file(`、`POOL.probe_port_entry(body.get("port"),`）。
- `tools/baseline_stats.py` 只读 `server.py` 统计路由；`tests/run_all.py` 模块加载全程持
  `runtime/.run-all-import.lock`（`fcntl.flock`）以避免 `test_api` import `server.py` 时构造
  Pool 写 `runtime/local.json` 的并发竞争；加载 15 个模块，SKIP 仍失败。

### 5. 工具/脚本/部署入口

- 部署/启动件不改：`start.sh` 执行 `.venv/bin/python server.py`；`Dockerfile` `COPY . /app`（会包含
  新包）+ `CMD ["python","-u","server.py"]`；`deploy/mihomo-pool.service` `ExecStart=.../server.py`；
  `deploy/docker-smoke.sh` 调 `/health`、`/api/v1/status`；`deploy/docker-entrypoint.sh`、`deploy/nas/*`
  不动。`start.sh`/`stop.sh`/`deploy.sh`/`Dockerfile` 不修改，保持 `python3 server.py` 无参数启动等价。
- `tools/*.mjs` 不 import server；`tools/baseline_stats.py` 需随路由迁移扩展扫描 `mihomo_pool/**`
  （只读脚本，不改输出格式/判据）；CI `docker.yml` 的 PR paths 过滤原本未列 `mihomo_pool/**`，
  检查退回后按本次修复项补上（仅 PR paths 最小改动，不改部署/鉴权/生产，YAML 已校验）。

### 6. 状态文件/计数/刷新/错误/恢复

- 本轮不改任何状态写入逻辑与字段：`Pool` 仍负责 state/refresh/error/recovery；迁移只是把
  `server.py` 的 HTTP 路由/helper 搬到 `mihomo_pool/adapters/web` + `mihomo_pool/adapters/sources`，
  `save_local_node_file` 搬到 `runtime/localnode.py`（显式传核心/根目录），`_convert_*` 搬到
  `adapters/sources/fetch.py`（显式 config/log/url opener），公网探测搬到 `adapters/probe/public_ip.py`。
- 关键不变断言：M0-2 契约快照（35 唯一路径/36 method+path、成功/失败形状、静态/公开/鉴权边界）
  全绿；四类边界回归（历史恢复同步/回滚、`ipq_enabled=0` 纯度账本、多来源 `diff.analysis`、
  cron 不可调度 400）仍由既有测试全绿守护。
- 源码文件名常量快照：移动后保留 `local-node.yaml`、`subscription.yaml` 等常量，不引入新
  未登记状态文件名。

## 方案

新增包骨架（只放本轮需要的真实模块与空 `__init__.py`，不预写 M1-2/M2 逻辑）：

- `mihomo_pool/runtime/config.py`：`load_env(root, env=None, environ=None)`（显式传入根目录/环境，
  不变 `.env` 后环境覆盖语义，只收 `MPOOL_*`）、`Config`（显式字段与 fail-closed 校验，吸收旧
  `HOST/PORT/TOKEN/CONTROLLER/PORT_RANGE/BIN/SUBCONVERTER/CONVERT_TIMEOUT/各端口/history 上限/
  public_ip` 默认值）、`config_from_env`/`load_config`。模块级仅常量/类/函数，无 I/O。
  保留精确表达式 `ENV.get("MPOOL_CONTROLLER") or "127.0.0.1:9095"` 供 `test_env` 守卫。
- `mihomo_pool/runtime/version.py`：`panel_version(root, env=None, environ=None)`（原 image/git/mtime
  逻辑与返回形状不变；import 期不调用，由 `create_app` 启动时显式计算或注入）。
- `mihomo_pool/runtime/localnode.py`：`save_local_node_file(app, text=None)`（显式 app/pool/root/log，
  保持 `LocalNodeUnavailable` 返回 None 与写盘路径/错误日志等价）。
- `mihomo_pool/adapters/sources/fetch.py`：`SourceImporter(config, log)`，提供 `convert_or_explain`
  （原 `_convert_or_explain`，读 config 的 subconverter/timeout/max_import_bytes）、
  `convert_hint`、`converter_is_local`、`output_kind`、`scrub`、`clean_detail`、`fetch_source`
  （原 `_fetch_source_for_pool`，返回 `{"data","convert"}`，与 Pool 刷新/cron 共用）；
  本机 converter 每次按 `ProxyHandler({})` 显式 open（不读环境代理、无 import 期 opener 单例）。
- `mihomo_pool/adapters/probe/public_ip.py`：`PublicIpProbe(config, log=None, cache=None, clock=None)`
  提供 `get()`/`info()`，显式缓存字典与时钟注入，默认 `urllib.request.urlopen` 走属性查找便于
  mock；不建连接直到调用。
- `mihomo_pool/adapters/web/views.py`：`auth_state`、`query_flag`、`origin_url(headers, port)`、
  `announce_host`、`vmess_link`、`local_view(app, headers)`；纯计算/不持有全局。
- `mihomo_pool/adapters/web/handler.py`：`make_handler(app, config)` 返回绑定注入 app/config 的
  `BaseHTTPRequestHandler` 子类；保留 `do_GET`/`_route_get`/`do_POST`/`_route_post` 里的路径比较
  与所有路由/错误映射/日志/鉴权/静态防穿越语义；把每个路由体拆成 ≤80 行小方法，dispatch 为
  一行调用；`make_handler` 对缺失/错误 app/config fail-closed。`pool` 始终来自 `self._app.pool`，
  无模块级单例。
- `mihomo_pool/runtime/app.py`：`App` 持有 `config/pool/log/panel_version/importer/probe` 并暴露
  `public_ip()/public_ip_info()/convert_or_explain()/fetch_source()/save_local_node_file()/local_view()`；
  `create_app(config, pool=None, ...)` 组合根：校验 config、未注入则构造真实 `mihomo_mgr.Pool`，
  注入 `pool.source_fetcher = app.fetch_source`，计算/注入 `panel_version`；错误 config/缺注入
  由 `make_handler`/`make_server` fail-closed；模块级无 I/O/单例。
- `mihomo_pool/runtime/server.py`：`Lifecycle(app, config, log=None, thread_factory=...)` 与
  `make_server(app, config, host=None, port=None)` 返回显式 server handle（`.httpd`/`.port`/
  `start_background()`/`stop_background()`/`serve_forever()`/`shutdown()`）；后台 `startup`/`localnode`
  线程只由 `start_background()` 启动，`stop_background()` 通知/join 并调用 Pool 的
  `stop_source_scheduler`/`stop_autotest`/`stop_singbox`（存在则调，兼容假池）；无信号处理改动；
  `run()` 保持 serving 日志格式与启动顺序。
- `mihomo_pool/{__init__,domain/__init__,app/__init__,adapters/__init__,adapters/store/__init__,
  adapters/mihomo/__init__,adapters/sources/__init__,adapters/probe/__init__,
  adapters/web/__init__,runtime/__init__}.py`：仅 docstring 的空骨架（store/mihomo 不写假实现）。
- `server.py` 变薄：只 `sys.path` 设置、`main(argv=None)` 调用 `load_env`/`load_config`/`create_app`/
  `make_server` 并启动；支持 `--help`/`-h` 打印用法退出 0（无参数旧行为不变）；无模块级 ENV/POOL/
  handler/副作用。旧 `main()` 线程/启动日志/端口/服务行为保持等价。

测试与守卫迁移：

- `tests/test_architecture.py`：`collect_routes()` 扩展为 AST 扫描 `server.py` + `mihomo_pool/**/*.py`
  的 handler 函数（保持精确计数/逐路径对照/报多出缺少，不放宽）；新增/保持 import 无副作用子进程
  守卫并把 `server` 与全部 `mihomo_pool.*` 纳入干净临时 cwd 导入检查（断言不建 `runtime/`/`configs/`、
  不改 env、不起线程/子进程/不跑 git）；新增组合根注入/生命周期/fail-closed 守卫与负例。
- 测试迁移：新增 `tests/webfixture.py` 测试辅助（临时根 Config + `create_app`/`make_handler`/
  `make_server` + 固定 panel_version/log），把 6 个测试模块的 `srv.*` 全局引用迁移为显式 app/config
  注入；`FakePool` 不变语义；`test_contract` 的临时根/static/configs 仍经 config.root；patch 目标
  迁移到新模块对象但断言强度/用例数不降；`test_docs` 路由正则、`test_panel_js` 源码扫描改为新
  路径/新字面量（保留同等断言）；`test_env` 改测 `runtime.config.load_env/load_config` 与
  `ENV.get("MPOOL_CONTROLLER") or "127.0.0.1:9095"` 新位置；`test_import_convert` 改测
  `SourceImporter` + 真 Handler 注入；`test_listeners_watch` 改注入；`test_mgr` 不需改。
- `tests/run_all.py`：去掉 `runtime/.run-all-import.lock`（验证 import 全模块无副作用后）；保留
  `modules` 与 SKIP 失败语义；`tools/baseline_stats.py` 路由扫描同步覆盖新包。
- 文档：新增本计划；按需更新 `docs/ARCHITECTURE.md`/`docs/TEST_PLAN.md` 记录包落点/守卫与测试数。

## todo

- [x] 写“红”守卫/测试：干净临时 cwd 导入 `server` + `mihomo_pool.*` 无副作用（文件/线程/子进程/
      git/env）、无模块级 `POOL` 单例、`create_app`/`make_handler`/`make_server` 注入与 fail-closed、
      生命周期 start/stop 无泄漏、组合根只读路由可用（临时端口/临时根）。
- [x] 实现 `mihomo_pool/` 包骨架与真实模块：config/version/localnode/fetch/probe/views/handler/
      app/server；逐项迁移现有 server 行为（路由/错误/鉴权/静态/日志/下载头/状态）。
- [x] `server.py` 变薄与 `--help` smoke；确认 `python3 server.py` 无参数启动等价，部署件未改。
- [x] 迁移测试辅助与 6 个测试模块、源码扫描测试、`test_env`、`test_import_convert`、
      `test_listeners_watch`、`test_architecture`、`test_docs`、`tools/baseline_stats.py`。
- [x] 去掉 `tests/run_all.py` import flock；验证全模块 import 无残留副作用（若 `mihomo_mgr` 有则
      记录证据/最小锁，否则删除）。
- [x] 负例反向验证红→绿（模块级写盘/建目录/起线程/`POOL = ...`、错误 config、缺注入、生命周期
      泄漏），恢复后全绿。
- [x] 全量门禁 + `python3 server.py --help`/临时根启动 smoke；记录条数/耗时。
- [ ] 更新 plan 结果/影响面/回执；`neat-freak` 收尾；提交分支推送开 PR，发 `worker_done`。

## 验收

- `mihomo_pool/` 含 `domain/`、`app/`、`adapters/{store,mihomo,sources,probe,web}/`、`runtime/`；
  只放本轮真实模块与空骨架，无假实现/M1-2/M2 逻辑；模块 ≤1000 行、函数 ≤80 行、domain 纯度/
  依赖方向/模块级副作用守卫全绿。
- `server.py` 与 `mihomo_pool/**` import 无文件/目录写、无网络、无线程/子进程、无 `.env` 读取/
  环境改写、无 git、无模块级 Pool 单例；`POOL` 仅由 `create_app` 显式构造注入。
- `create_app(config)`、`make_handler(app, config)`、`make_server(app, config)` 可用 FakePool/临时
  配置起本地 HTTP；错误/缺配置 fail-closed；生命周期可显式 start/stop，import/构造无后台线程，
  无泄漏。
- M0-2 契约快照、路由计数（35 唯一 / 36 method+path、GET 13 / POST 23）、鉴权/静态防穿越/错误
  语义/状态文件/默认值/端口段不变；既有测试不删不弱化；`run_all.py` 0 skip 且已去 import flock
  （如保留残留锁需证据）；三条门禁 + smoke 全绿。
- 不触碰 danger 区/部署件/生产/NAS；不 tag/不发布；只推 origin。

## 自主执行依据

- 动作：在隔离 worktree 分支内新增包/薄入口、迁移测试、更新本计划与必要只读文档/基线脚本。
- 可写路径：`mihomo_pool/**`、`server.py`、`tests/**`（测试/夹具/runner）、`docs/plan/m1-1-composition-root.md`、
  `docs/ARCHITECTURE.md`/`docs/TEST_PLAN.md`（如守卫/测试数变化）、`tools/baseline_stats.py`（路由扫描
  位置同步）。不改部署件、`.env`、`runtime/`/`configs/`、`bin/`、`start.sh`/`stop.sh`/`deploy.sh`/`Dockerfile`。
- 依据：SOUL/project-owner §7 可逆项目内改动 + 任务书 item 219 明确范围/验收；基线取最新
  `origin/master` `9722daa`，独立 worktree。
- 时间：2026-12-17。
- 回滚：`git revert <commit>`（单一提交/PR）；恢复运行入口即回到旧 `server.py` 单文件实现；
  不涉及数据/部署/迁移，无运行态副作用。

## 拆分决策

M1-1 全量可在一个 PR 内闭合（包骨架 + 组合根 + 测试迁移 + 去 flock 互相依赖，拆开会留半成品
或临时兼容层）；不按 PR_PLAN 拆两个 PR。M1-2 纯领域抽取/差分、M2 Store/迁移按 RFC 后续串行。

## 结果

### 改动文件（均在隔离 worktree，未碰部署/生产/NAS/危险区）

- 新增包骨架与实现：
  `mihomo_pool/__init__.py`、`mihomo_pool/domain/__init__.py`、`mihomo_pool/app/__init__.py`、
  `mihomo_pool/adapters/__init__.py`、`mihomo_pool/adapters/store/__init__.py`、
  `mihomo_pool/adapters/mihomo/__init__.py`、`mihomo_pool/adapters/sources/__init__.py`、
  `mihomo_pool/adapters/sources/fetch.py`、`mihomo_pool/adapters/probe/__init__.py`、
  `mihomo_pool/adapters/probe/public_ip.py`、`mihomo_pool/adapters/web/__init__.py`、
  `mihomo_pool/adapters/web/views.py`、`mihomo_pool/adapters/web/handler.py`、
  `mihomo_pool/runtime/__init__.py`、`mihomo_pool/runtime/config.py`、
  `mihomo_pool/runtime/version.py`、`mihomo_pool/runtime/localnode.py`、
  `mihomo_pool/runtime/app.py`、`mihomo_pool/runtime/server.py`。
  `domain/`、`app/`、`adapters/store/`、`adapters/mihomo/` 只放 docstring 空骨架，不写假实现或
  M1-2/M2 逻辑。
- `server.py`：从 1168 行变薄为 47 行（退回修复加入 argparse 拒绝未知参数）；`main(argv=None)`
  支持 `-h/--help` 与显式参数拒绝，显式
  `load_env(root)`/`load_config`/`create_app`/`make_server`/`server.run()`；无模块级
  `POOL/ENV/TOKEN/PANEL_VERSION/PUBLIC_IP_CACHE/ROOT`，import 无 `.env`/git/文件/线程/子进程。
  无参数启动顺序/端口/日志格式/服务行为与旧 `main()` 等价；`start.sh`/`Dockerfile`/部署件未改。
- `.gitignore`：把仓库根状态目录规则锚定为 `/runtime/`、`/configs/`，避免误忽略
  `mihomo_pool/runtime/` 包源码（包运行时目录必须随 PR 提交）。
- 测试迁移与守卫：
  `tests/run_all.py`（去掉 `fcntl`/`.run-all-import.lock`，新增 `test_composition_root` 模块）、
  `tests/webfixture.py`（共享显式 app/config 夹具，固定 `FAKE_PANEL_VERSION`）、
  `tests/import_guard.py`（退回修复新增共享静态守卫）、`tests/import_probe.py`（退回修复新增
  全树快照/audit hook 动态探针）、`tests/test_composition_root.py`（原 7 条 + 退回修复 7 条）、
  `tests/test_api.py`、`tests/test_contract.py`、`tests/test_env.py`、`tests/test_import_convert.py`、
  `tests/test_listeners_watch.py`、`tests/test_panel_js.py`、`tests/test_architecture.py`、`tests/test_docs.py`。
  迁移后彻底去掉 `srv.POOL/TOKEN/ROOT/SUBCONVERTER/MAX_IMPORT_BYTES/CONVERT_TIMEOUT/Handler/
  auth_state/local_view/panel_version/subprocess/urllib` 全局引用；所有 HTTP 用例注入
  `create_app`/`make_handler`，根目录用临时目录（`TestApi` 把 `index.html`/`static` 复制进临时
  根），真 Pool 用例显式把临时 Pool 注入 `app.pool`，不再读写真实 `runtime/`。
- 源码扫描/基线同步：`tests/test_architecture.py::collect_routes()` 改为 AST 扫描 `server.py`
  + `mihomo_pool/**/*.py`（保留 35 唯一路径/36 method+path/13 GET/23 POST 与契约/文档逐项对照；
  顺手修了该守卫里 `Import` 节点访问 `node.level` 的既有 AttributeError，守卫从此真正执行）；
  `tests/test_docs.py::_routes()`、`tests/test_panel_js.py` 三处源码断言、`tools/baseline_stats.py`
  同步扫描新包/新字面量（保留同等断言强度；未放宽）。
- 文档：`docs/ARCHITECTURE.md`、`docs/TEST_PLAN.md`、`docs/STATE_MIGRATION_MATRIX.md` 同步
  M1-1 落地状态、路由扫描点、1007 条/16 模块与旧 import 锁说明；未改 `.dsh/skills`/pipeline/规则母本。
- 未新增状态文件名常量：`tests/fixtures/state_files_snapshot.json` 不变；`local-merged.yaml` 下载头
  用整句 `Content-Disposition` 字面量，不触发新常量。

### 门禁与 smoke 实测（最终实现，2026-12-17）

- `baseline_stats.py`：`server.py` 47 行；唯一 `/api/v1` 路径 35、GET 13、POST 23、method+path 36、
  共享 `/api/v1/settings`；测试总数 1007（原 999 + 退回修复 8），`run_all.py` 16 个模块
  （原 15 + `test_composition_root`）。
- `.venv/bin/python tests/run_all.py`：`Ran 1007 tests in 82.525s`，`OK`，`1007/1007 passed`，
  退出 0，无 SKIP。
- `node tools/ui-audit.mjs`：`52 pass / 0 warn / 0 fail · 14 项检查域`，`ui-audit: OK`，42ms，退出 0。
- `node tools/contrast-check.mjs`：`42/42 过 4.5:1`，21ms，退出 0。
- `node tools/panel-nodes-smoke.mjs`：4 段输出全 OK（节点页/延迟/出口 IP/地理/状态；
  `testAll OK` / `runNodeTest OK` / `release OK` / `conflict OK`），3251ms，退出 0。
- `python3 server.py --help`：临时 cwd 运行，输出 `usage: server.py [--help]`，退出 0，临时目录无残留。
- 临时根+临时端口启动 smoke：复制 `server.py`/`mihomo_mgr.py`/`mihomo_pool`/`index.html`/`static`
  到临时根，`MPOOL_PORT=<随机>`/`MPOOL_CONTROLLER=127.0.0.1:1` 启动；日志首行
  `mihomo-pool serving on 0.0.0.0:34111 ...`，`/health` 200 `{ok:true,runtime_ok:false,nodes:0}`、
  `/api/v1/status` 200 `ok:true`，总耗时 273ms，退出 0；`runtime/`/`configs/` 仅建在临时根，
  主检出无状态写入。
- 关键反向验证（恢复后全绿）：
  1. 临时给 `server.py` 追加 `POOL = object()` + 顶层 `open(...).close()`：新守卫
     `test_production_modules_have_no_module_level_globals_or_calls` 与
     `test_import_server_and_package_in_clean_cwd_has_no_side_effects` 均红（报告
     `module global POOL`、`call at module level`、`server.py exposes module global POOL`）；
     恢复后 `GREEN_RESTORE_EXIT=0`（10 tests OK）。
  2. 临时给 `mihomo_pool/adapters/web/views.py` 追加 `threading.Thread(...).start()`：
     `test_import_has_no_module_level_side_effects` 红（`存在模块级副作用/单例（import 会执行）：
     [(111, 'Expr')]`）；恢复后架构/组合根 10 条全绿。
  3. 静态守卫合成负例 `tests/test_composition_root.py` 覆盖 `POOL = build_pool()`、
     mkdir、thread、open 写、环境变量写入，均判 violation；真实生产文件扫描为 []。
- 四类边界回归：历史恢复同步/回滚、`ipq_enabled=0` 纯度账本、多来源 `diff.analysis` 归属、
  cron 不可调度 400 均随 1007 条全绿；M0-2 契约快照 9 条全绿（35/36 路由与成功/失败形状、
  鉴权/公开/静态边界不变）。

### 边界与守卫（`Pool.__init__` 隐式写盘说明）

- 本轮未改 `mihomo_mgr.py`/`Pool` 构造/store 行为（M2 Store 迁移范围）：`Pool.__init__` 仍会在
  显式构造时建目录/写状态文件，但**import 路径绝不构造 Pool**；只有真实入口 `server.py::main()`
  调用 `create_app(config)`（未注入 pool 时）才构造真实 `Pool`。所有组合根/HTTP 测试都显式注入
  FakePool/临时 pool + 临时 Config，`tests/test_composition_root.py` 断言 import `server` 与全部
  `mihomo_pool.*` 不写盘/不建 `runtime`/`configs`/不改 env/不起线程/不跑 git/subprocess，且构造
  `create_app(..., pool=...)`/`make_handler`/`make_server` 不建目录、无后台线程；后台线程仅
  `Lifecycle.start()`/`Server.run()` 显式启动，`stop()` 调停并 join，`Test` 验证无泄漏。
- `server.py`/`mihomo_pool/**` 模块级 AST/静态守卫：禁止模块级 `POOL/ENV/TOKEN/...` 与调用/写文件/
  条件副作用；架构测试原有模块级副作用守卫、模块 ≤1000 行、函数 ≤80 行、层依赖/domain 纯度均通过。
- 未改危险区：`start.sh`/`stop.sh`/`deploy.sh`/`Dockerfile`/`deploy/`/`.env`/`bin/mihomo`/
  `index.html`/`static/`/`pipeline.conf`/仓库 `runtime/`、`configs/`、`MPOOL_TOKEN`/鉴权逻辑/
  端口段/生产/NAS/tag 均未触碰（原实现轮 CI 未改；退回修复仅按检查要求给
  `.github/workflows/docker.yml` 的 PR paths 增 `mihomo_pool/**` 一行）；已提交当前 worktree
  分支并推 origin（PR #148）。

### 偏差与回滚

- 偏差：新增最小 `--help` 便于无副作用入口 smoke（无参数行为不变）；新增 `tests/test_composition_root.py`
  与 `tests/webfixture.py`；修正架构依赖守卫的既有 `Import` 节点 `node.level` 属性错误（不弱化，
  反而让守卫生效）；文档更新了架构/测试计划/状态矩阵，未改共享 skill/pipeline（release skill 中
  版本来源路径的既有措辞未改，避免越界；后续如允许可单独同步）。
- 回滚：`git revert <M1-1 提交>`（恢复旧 `server.py` 单文件实现与旧测试），不涉及数据/部署/迁移，
  无运行态副作用；或部署侧继续使用上一版镜像。

## 检查退回修复（PASS-WITH-FOLLOWUP，2026-12-17）

检查报告：`/home/xirizhi/.orca/bots/mihomo-pool/scratch/check-m1-1b.md`（原 head
`23a17f2efa57e4f699584fd39212780cd9bc2658`，结论 PASS-WITH-FOLLOWUP）。本轮在同一分支
`refactor/m1-1-composition-root` / PR #148 追加修复 commit；最终 head 见 PR/worker_done。
不改 danger/部署件/生产/NAS，不 merge/tag/push master。

### MAJOR：导入纯度/模块级副作用守卫假阴性（已修）

- 共享静态守卫 `tests/import_guard.py`（`test_composition_root.py` 与 `test_architecture.py`
  共同调用）：扫描 module/class body，覆盖 `FunctionDef`/`AsyncFunctionDef` 的 decorators
  （拒绝 call/非白名单 decorator）、default args（含 kw/posonly）、annotations，class bases
  与 class keywords（含 `metaclass=`）、module/class 赋值中的可变容器（list/dict/set/推导式）
  与任意非纯调用；模块级 `POOL/ENV/...` 仍禁止。为满足可变容器规则，生产常量
  `FETCH_HEADERS`/`_CONVERT_HINTS`/`STATIC_TYPES` 改为 `MappingProxyType(...)`（只读语义不变）。
- 动态守卫 `tests/import_probe.py`：把整棵仓库复制到独立临时 repo（忽略真实 `.env`/runtime/
  configs/bin/.git 等，保留 `mihomo_pool/runtime/`），在独立干净 cwd 启动子进程 `-B`
  导入 `server` + `mihomo_mgr` + 全部 19 个包模块（共 21 模块）；repo 副本与 cwd 都做递归
  文件树（含目录、size、mtime、SHA256）前后快照；repo/cwd 各放 sentinel `.env`
  （`MPOOL_TOKEN=must-not-load-sentinel`）；`sys.addaudithook` 在任何 `.env` 打开（读或写）、
  写模式 open、目录/文件变更、网络/subprocess/thread start 时立即失败；同时断言 env 不变、
  无线程、无模块级 `POOL/ENV/TOKEN/PANEL_VERSION/PUBLIC_IP_CACHE`。
- 负例（保留原断言不弱化）：
  - 静态合成负例扩到 default-arg 写文件、default-arg 读 `.env`、decorator call、class base call、
    `metaclass=evil()`、module dict/list/set cache；两个测试模块各判红。
  - 动态负例：`tests/test_composition_root.py` 新增
    `test_dynamic_probe_catches_default_arg_file_write`、
    `test_dynamic_probe_catches_sentinel_env_read`（临时副本变异 → 探针非 0/报
    `forbidden file write during import` / `forbidden .env read during import`）。
- 红→绿证据（临时变异，不改真实 `.env`）：
  - 旧守卫（commit `23a17f2`，3 条测试）在临时 repo 的 `views.py` 追加
    `def _leak_probe(_=open(__file__ + '.leak_probe.txt','w').close())` 后仍 `OK`（exit 0，
    `leak_created=True`），独立复现假阴性。
  - 新守卫同变异：exit 1，报告 `111: impure default arg: ...` 与动态探针
    `forbidden file write during import`；恢复 views 后 exit 0。
  - sentinel env 读变异：直接运行动态探针 exit 1，stderr 为
    `AssertionError: forbidden .env read during import: <temp>/repo/.env`；恢复 views 后 exit 0。

### MINOR/NIT 修复

- **CLI 未知参数**（`server.py`）：`_parse_args` 用 `argparse.ArgumentParser(add_help=False)`
  拒绝未知参数并返回 exit 2；`--help`/`-h` 仍输出原 `USAGE` 退出 0；无参数行为不变；
  拒绝发生在 `load_env`/`load_config`/`create_app` 之前，不建目录/不初始化 compose。
  证据：临时 repo 旧 `23a17f2` 的 `server.py --bogus` timeout 退出 124 且 `runtime/=True,
  configs/=True`；新 `server.py --bogus` exit 2、`runtime/=False, configs/=False`、stderr
  `server.py: error: unrecognized arguments: --bogus`。测试
  `test_server_rejects_unknown_args_exit_2_without_composing`（+ help 同时测 `-h`）。
- **CI PR paths**（`.github/workflows/docker.yml`）：`pull_request.paths` 增 `mihomo_pool/**`
  （最小改动；master push/tag/deploy job/鉴权/生产均未动）；`yaml.safe_load` 校验通过。
- **Lifecycle stop**（`mihomo_pool/runtime/server.py`）：`Lifecycle` 增加 `join_timeout`、
  `last_stop_errors`、`_stopped` 幂等状态；stop 钩子/join 异常逐条记录并 `app.log`，不静默吞；
  `stop()` 返回 bool（有存活 worker 或停止钩子异常返回 False；有存活时保持 `_started=True`，
  不重复拉起；已完成后再 stop 幂等返回同一结果且不再调钩子）；仍存活时记录
  `lifecycle stop incomplete, still alive: ...`。
  测试：`test_lifecycle_stop_logs_errors_and_is_idempotent`、
  `test_lifecycle_slow_stop_keeps_started_and_blocks_duplicate_workers`（`join_timeout=0.05`，
  不挂测试，释放后二次 stop 转绿）。
- **NIT Server.run/shutdown**（同文件）：`Server.serve_forever()` 记录 `_serving` 事件，
  `shutdown()` 仅在 serving 时调 `httpd.shutdown()`，并 `_close_httpd` 幂等关闭（`shutdown()`
  先于 `serve_forever()` 不再阻塞在 `BaseServer.shutdown()`）；`run()` 走 `serve_forever()`
  wrapper 并在 finally 停生命周期/关 httpd。测试：
  `test_server_run_and_shutdown_roundtrip`（真实临时端口 `/health` → shutdown → run 线程退出）、
  `test_shutdown_before_serve_forever_does_not_deadlock`。

### 本轮门禁/smoke（修复后）

- `tests/run_all.py`：`Ran 1007 tests in 82.525s`，`OK`，`1007/1007 passed`，exit 0，0 skip；
  新增测试：`test_composition_root.py` +7（7→14），`test_architecture.py` +1（17→18），合计 +8
  （999→1007，`baseline_stats.py` 实测）。
- `node tools/ui-audit.mjs`：`52 pass / 0 warn / 0 fail · 14 项检查域`，exit 0，34ms。
- `node tools/contrast-check.mjs`：`42/42 过 4.5:1`，exit 0，22ms。
- `node tools/panel-nodes-smoke.mjs`：四段 testAll/runNodeTest/release/conflict 全 OK，
  exit 0，3.257s。
- 临时根启动 smoke（复制仓库到临时根，隔离端口，SIGINT）：`/health` 200
  `{ok:true,runtime_ok:false,nodes:0}`、`/api/v1/status` 200 `ok:true`，exit 0，111ms；
  `runtime/`/`configs/` 仅建在临时根。
- 原通过项不回退：35 唯一路径 / 36 method+path（13 GET/23 POST）、共享 `/api/v1/settings`、
  import 无副作用、行为 parity、契约快照 9 条、四类边界回归随 1007 条全绿；未触危险区
  （仅新增 `.github/workflows/docker.yml` 的 PR paths 行，按检查要求明确最小改动）。
