# item 61：开端口前先查宿主占用

> 分支 `guicaiyue/mpool-port-occupy`（从 master 804bff8 切出）。只推 origin，不碰 upstream。
> 不动 NAS、不碰生产、不改 autoloop 规则；`runtime/`、`configs/` 里的运行态文件只读。

## 现象（2026-12-13 首次上线失败的同一类问题）

NAS 上 21063 被 Home Assistant 占着，而池子的端口段是整段的 21000-21999，部署预检把上线拦了。
面板这侧更糟，2026-12-13 实测（`bin/mihomo` v1.19.33）：

1. 先用一个普通 socket 在 `0.0.0.0:20998` listen（冒充外人占端口）；
2. `PUT /configs?force=true` 交一份带
   `listeners: [{name: "PORT-20998", type: "mixed", port: 20998, listen: "0.0.0.0", proxy: "DIRECT"}]`
   的配置；
3. **内核回 `204`（成功）**，只在日志里打一行：
   `level=error msg="Listener PORT-20998 listen err: listen tcp 0.0.0.0:20998: bind: address already in use"`
4. `Pool.apply_port_entries()` 认为成功、`os.replace` 写盘，面板显示条目已开通——而那个端口上
   应答的是别人的服务。

结论：「内核会报错」这条假设不成立，必须由面板在开端口前自己查一次。

## 基线（动手前实测，2026-12-13，本工作树）

- `.venv/bin/python tests/run_all.py` → `325/325 passed`，OK，无 SKIP（含真内核 `bin/mihomo -t` 那条）。
- `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`，OK。
- `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。
- 本机 20000-20999 段当前无监听（`ss -ltn` 计数 0）：用例里自己占口才是唯一变量。

## 方案

加一个模块级 `host_port_busy(port)`：在本进程里对 `0.0.0.0:port` 与 `[::]:port`（best-effort）
各做一次 `bind + listen`，成功立刻 close 并返回 False；`EADDRINUSE` 返回 True。
不读 `ss` / `/proc`——镜像里不一定有，而且要跨环境可用。带 `SO_REUSEADDR`（不是
`SO_REUSEPORT`）：TIME_WAIT 不算「被占用」，而 `SO_REUSEPORT` 会让我们和真监听者一起 bind 成功、
把「已占用」误报成空闲。

两个调用点，都按需查候选的那几个口，不做全局扫描：

1. **新建端口条目**（`save_port_entry`，`existing is None` 时）：端口不是本池任何一条现有条目
   占的，就先 `host_port_busy()`；占了直接 `PoolError`（沿用现有 → 409 的路），文案
   `端口 N 已被别的进程占用`，**在改动 `port_entries` / 落盘之前抛**，所以不写盘、不动现有条目。
   改**自己已有条目**不做这个检查：我们自己的 mihomo 监听会让 bind 失败，那是正常的。
2. **按国家分区分配端口**（`_allocate_zone_port`）：候选口先看 `used`（本池已有条目 + 本轮
   已分配），再看 `host_port_busy()`——被外人占着的口不算空闲，绝不会分给某个国家；绑定端口
   （`settings.country_bindings`）复用那条路上，如果绑定口不是本池现有条目的口且被别人占着，
   就当它不可用、重新找一个口，`_zone_plan` 会把新口写回绑定表（`bindings[code] = port`）。

预览与同步共用 `_zone_plan()`（现成结构），改动只在 `_allocate_zone_port` 里，所以两边报的
是同一批端口，不各写一份。

取舍：不在 `apply_port_entries()` / 每次 reload 前做全范围预检——那会把「一条条目保存」变成
一次 1000 个口的扫描，而且 reload 是热路径（自动测速每轮都触发）。只查「这次真要开的那个口」。

## todo

- [x] 1. `host_port_busy(port)`：模块级函数，`bind(0.0.0.0:port)` + `bind([::]:port)` best-effort，
      `EADDRINUSE` → True；成功立刻 close；其他 errno 不算占用（无法判断时不要挡住运维）。
- [x] 2. `save_port_entry` 新建条目时查占用，`PoolError` 文案含「端口 N 已被别的进程占用」，
      抛在写盘/改表之前。
- [x] 3. `_allocate_zone_port` 跳过被外人占着的候选口；绑定口的复用要过同一道检查并在不可用时换口。
- [x] 4. `tests/test_mgr.py` 加 `TestPortOccupancy`：真占一个口、另一条口能建成、不写盘；
      分区同步跳过被占的 20000 且预览与同步一致；把 `host_port_busy` mock 成恒 True 时改已有条目仍成功。
- [x] 5. README 端口拓扑 / 国家分区两节补一句「面板开端口前自己 bind 一次查占用」。
- [x] 6. 门禁三条全跑并贴原始输出；用例数/检查项数以当轮输出为准。

## 验收判据

1. `POST /api/v1/portentries/save` 新建条目、端口被别的进程占着 → 可读错误（`PoolError` → 409）
   且不写盘、不动现有条目；改自己已有条目不受影响。
2. 分区同步不把外人占着的口分给任何国家。
3. 预览与同步报同一批端口（共用 `_zone_plan`）。
4. 三条门禁 exit 0，新增用例真占一个端口来钉住。

## 结果（2026-12-13 交付轮）

- 实现：`mihomo_mgr.py` 加模块级 `host_port_busy()`；`save_port_entry()` 在 `existing is None`
  时查一次；`_allocate_zone_port()` 的候选口与绑定口都过这道检查（绑定口只在这个口不归本池
  任何条目时才查）。
- 用例：`tests/test_mgr.py::TestPortOccupancy` 六条（真 socket 占 20097/20098/20000/20050）、
  `tests/test_api.py::test_portentries_save_on_an_occupied_port_is_409_and_writes_nothing`
  一条端到端（真 `Pool` + 真 socket + 真 HTTP 路由，409 而不是 500）。
- 先红后绿：实现前 `TestPortOccupancy` 3 失败 + 3 报错（`m.host_port_busy` 不存在 /
  被占的口照样建成 / 分区把 20000 分出去了）；实现后 6/6 绿。
- 定向破坏（确认用例真的钉住）：去掉 save 的占用检查 → 2 条红；去掉候选口的
  `host_port_busy` → 2 条红；去掉绑定口的 `host_port_busy` → 1 条红。改回即绿。
- 门禁（本工作树，未提交前）：`.venv/bin/python tests/run_all.py` → `332/332 passed`；
  `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`；
  `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。
- 未验：Docker 容器里跑（两份 compose 都是 `network_mode: host`，探测与内核同一个网络栈，
  所以结论应当一致；本轮没起容器）。
