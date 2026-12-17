# mihomo-pool

把一个 mihomo 实例变成**多出口代理池**：一个端口 = 一条**端口条目**，条目背后可挂多个节点，支持池内随机 / 按账号粘性 / 按用户名指定节点 / 链式中转；端口只在配置好的范围（默认 20000-20999）里开，数量不随节点数增长。自带管理面板与分配 API。

面板页头同时显示两个版本：`mihomo vX.Y.Z` 是 **mihomo 内核**版本，`面板 <12 位 sha> · <提交日期>` 是**面板自身**的构建版本（`GET /api/v1/status` 的 `panel_version` 字段）。内核版本在不同面板构建间往往相同，核对「两台机器是不是同一份面板」要看后者。

`panel_version` 有三个来源，看 `source` 字段就知道这个 sha 是从哪来的：

| `source` | 什么时候 | `commit` |
|---|---|---|
| `image` | 用仓库 `Dockerfile` 建的镜像（CI 传 `--build-arg GIT_SHA=<40 位提交号>`，写成容器里的 `MPOOL_BUILD_COMMIT`） | 构建时的提交号前 12 位 |
| `git` | 直接跑源码、有 `.git` | `git rev-parse --short=12 HEAD`，改了没提交带 `+dirty` |
| `mtime` | 无 `.git` 的源码包（不是镜像、也没有仓库） | 空串，`date` 是 `index.html` 的修改时间，`dirty` 是 `null`（**未知**，不是「干净」） |

所以线上（镜像）核对版本不用 SSH、不用翻部署日志：

```sh
curl -s -H "Authorization: Bearer $MPOOL_TOKEN" http://<面板地址>/api/v1/status \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"]["panel_version"])'
# {'commit': '<前 12 位提交号>', 'date': '', 'source': 'image', 'dirty': False}
```

`commit` 应该等于 `.env` 里 `MPOOL_TAG` 的**前 12 位**；对不上就是镜像与 `.env` 不是同一版。

## 架构与重构文档（RFC v2.1 / M0-1）

下一阶段智能化重构（SQLite 状态权威、Command/Effect、控制面智能、前端 ESM）的文档与契约基线见
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)（索引了 6 篇 ADR、状态迁移矩阵、API 契约、审批矩阵、
默认值、827 例测试映射与 17 PR 计划（RFC 正文 16 为笔误，按 §8 表 17 项为准））；基线数字可用
`python3 tools/baseline_stats.py` 复算。
已落地的来源/节点/端口重构历史设计另见 [`docs/v2-redesign.md`](docs/v2-redesign.md)，两者不要混淆。

## 端口拓扑

| 端口 | 用途 |
|---|---|
| 8006 | 管理面板 + 分配 API（`.env` 里 `MPOOL_PORT` 可改） |
| 20000-20999 | **端口条目**：面板「端口」页新建，一个端口一条 listener；范围由 `configs/ports.conf` 的 `range` 决定（默认 20000-20999，5 位数，越界 409）。新建条目前面板自己先 `bind` 一次查这个口有没有被宿主上别的进程占着（占着 409，见「注意」） |
| 7893 | **本地直连 HTTP/SOCKS5**（无认证，出口=本机 DIRECT），`MPOOL_LOCAL_PORT` 可改 |
| 17990 | **本地直连 vmess 节点**（UUID 认证，出口=本机 DIRECT），给 clash 客户端当节点用，`MPOOL_LOCAL_VLESS_PORT` 可改 |
| 9095 | mihomo external-controller（仅 127.0.0.1，随机 secret，位于 `runtime/secret`） |
| 7894 | 纯度探测口（**仅 127.0.0.1**，`MPOOL_IPQ_PORT` 可改）：配合内部 HUB-PROBE 组逐节点探测出口 IP，外部请勿依赖 |

7890/7891/7892 三个共享出口和 17901+ 逐节点端口已退场：不再有「固定 / 轮换 / 分配」三个固定端口，也不再按节点数开端口。端口条目的四种模式：

| 模式 | 怎么用 |
|---|---|
| `random` | 一个 listener 绑一个轮询组，请求依次落到成员节点；不需要账号 |
| `sticky` | 同一个端口上按账号做一致性哈希，同一账号恒定同一节点；账号→节点映射写成 IN-USER 规则（组做未映射账号的兜底），账号密码由服务端派生（面板「连接信息」可复制） |
| `specify` | 每个成员一个用户名，用不同用户名打同一个端口即可指定节点；不认识的用户名走该端口的池组兜底 |
| `chain` | 落点节点（第一个成员）经 `via` 中转，出口是落点节点的 IP；手写的 `via` 一律照拼（慢不摘），只有「`via` / 落点不在本次节点名单」才整条跳过，测速不达标只写 `warn_reason` 提示、不改出口路径 |

条目保存在 `runtime/port_entries.json`，重载与重启沿用；停用条目只是不生成 listener，配置保留。端口条目生成的组名是 `POOL-<端口>`，用户名以 `u<端口>-` 开头。

「测通」按条目自己的账号去打：sticky / specify 默认用账号列表第一个（按钮 title 写清默认账号，结果行写「账号 X」；多账号不会替你挑第二个），random / chain 不带账号并在结果行明写「本条目不区分账号」；不通时按账号测的那次把账号留在原因行。账号列表与「连接信息」同源（后端 view 的 `credentials`），凭据不在面板里另算一份。

条目成员是**固定名字**，而订阅里的住宅节点会轮换名字：换完之后条目引用的节点全都不在池里，这一条 listener 就不生成（面板成员列 `0/N`、状态写「成员都被禁用或不可用」）。两个口径别混：

- `members_state`（`GET /api/v1/portentries`）：`ok` / `partial`（丢了一部分，条目仍生成）/ `dead`（一个都不在，不生成）/ `unknown`（内核没起来或节点名单还没建立——**判不了**，不是失效结论；这时不给重挑，也绝不把「没加载」当死）。
- 修复是**显式动作**：`POST /api/v1/portentries/repair {"port":20001}`（面板行内「重挑成员」）。只补当前池里缺的那几个，还在池里的成员原地保留；替补优先门限内可用节点（同档按延迟升序），没有测速数据或超门限的排后面、同档按池内顺序（策略暂定，item 153 定稿只改 `_repair_candidates`）。sticky 的账号→节点映射跟着成员改，specify 的用户名由成员派生、自动重算；回执 `replaced` / `users_changed` / `credentials_changed` 逐条列出谁换成了谁，日志同样记一行。自动分区条目的成员由同步维护，不接受这个动作（409）。

`chain` 条目的判据分两层——**测速不达标不等于死**。一次现场反证（2026-12-12 的一条 `chain` 条目，当晚已经删掉）：落点与 `via` 在节点表里都是 `delay_ms: null / availability: timeout`，`portentries/probe` 连打 2 次却都 ok（3.7–3.8s，出口 IP 正是落点自己的）。原因是门限很紧：`max_ms` 是 500ms 时，301 个节点里这一轮能测出数的只有几十个（那一天是 58 个），「测速 timeout」多半只是这一轮没抢到测速名额。**这个个数每轮都在变，别把上面这句当当前数字**——现在是多少看 `GET /api/v1/status` 的 `cache_measured` / `cache_usable`。

- **`hard_dead`（才允许摘）**：`via` 或落点不在本次加载的节点名单里 → 整条条目跳过，原因 `via 节点不可用: <节点>` / `落点节点不可用: <节点>`。这是唯一的硬判据；没有加真实探活（生成配置是热路径，全量探活会拖慢），代码注释里写了为什么不用 `last_delays` 判死。
- **`slow`（不摘）**：`via` 测速超门限 / timeout / 没测过 → **照旧拼进 `dialer-proxy`**，出口路径一个字节都不改，只写提示：`via 偏慢：TH-Bangkok-h-471533-xxmu（测速 timeout，门限 500ms）`、`via 偏慢：<节点>（1127ms > 门限 500ms）`、`via 未测速：<节点>`；落点自己另一句 `落点偏慢：…`，两条用 `；` 分开。
- **不做 `auto_via`**：手写 `via` 不会被重选；但也**不该因为慢就被丢掉**。

`chain` 条目的三个字段，含义别混：

| 字段 | 含义 |
|---|---|
| `alive` | `1` = 链还在（`slow` 也算 1，因为拨号链没被改）；`0` = 实测不通或整条没生成 |
| `skip_reason` | **红**：这条没生成（`via` / 落点不在节点名单、越界、停用、缺 via…） |
| `warn_reason` | **为什么不是纯绿**：`degraded` 时是黄条提示（`via 偏慢：…`），`dead` 时是红的失败依据（`实测不通：…`）；颜色看 `state` |
| `state` / `state_label` | `ok` 可用 / `degraded` 慢但可用 / `dead` 实测不通 |

- `dead`（实测不通）只认「测通」明确失败、且结果在 `PROBE_STATE_TTL_S`（600s）内——不额外探活，也不拿一次旧失败把条目永远钉死；过期就退回测速口径。重启后 `probe` 记录清空，要重新点一次「测通」。
- 「测通」成功是比测速更硬的证据：只要有新鲜的 `ok` 结果，条目就是 `可用`，不管测速怎么说（上面那条 2026-12-12 的 `chain` 条目就是这一态），生成结果也不再喊「偏慢」。
- 生成结果的 `entry_reasons` 带 `kind`：`landing_slow` / `via_slow`（生成成功、出口不变）与 `via_dead` / `landing_dead`（确凿死、条目没生成，原因同时进 `skipped_entries`）。
- 其余模式 `alive` 仍是「成员里当前有**测速数值**的个数」，`state` 为空——那是成员池的活跃度，不是可用性。它和节点表读**同一批延迟**（同一份 `_visible_delays_with_ts`：上次落盘的 `last_delays` 打底、本轮内存 `cache` 覆盖同名；scoped 单节点补测只改目标节点，其它节点保留；全量测速替换整批；`"x"`/`None` 仍按已测超时），所以整份回执带 `delays_ts` / `delays_age_s`：这两个数是**某一轮测速**的结果，不知道是哪一轮时是 `null`（不是 0——`0` 会被读成「刚测的」）。

### 国家分区（自动条目）

开关 `country_zones`（默认关）打开后，每轮**自动测速跑完**会按国家重算一次自动端口条目：

- 每个国家一条 `random` 条目，名字是 `自动分区 · <国家名>`，身份字段是 `auto_country`（两位码）；同一个国家在实测出口国家、中文国名、节点名地区码三种写法下都折成同一把键（`jp-Tokyo` / `Japan` / `日本` 都是 `JP`）。
- 成员 = 延迟 ≤ `country_threshold_ms`（默认 1000ms）且未禁用的节点；超阈值、超时、被禁用都会移出，回来了再收进。
- 端口：`country_bindings`（国家→端口）绑定过就复用；没绑定就在允许范围里取最小的空闲端口。**被宿主上别的进程占着的端口不算空闲**——候选口先过 `used`（本池条目）再过一次本机 `bind` 探测，外人占着就跳过，绝不分给某个国家；绑定口如果不是本池条目的口且被别人占着，就换一个口并把新口写回绑定表。某国家阈值内 0 个节点 → 删掉该条目、把端口还回空闲池（绑定也随之放掉，免得面板两个国家同号）。
- 自动条目和手写条目互不越界：分配端口时跳过手写条目已用的端口；手写保存/停用/删除到自动条目身上一律 409（成员与启停只能由同步维护）。关掉开关等于清掉全部自动条目，手写条目不动。
- 同步失败写进 `last_error`，前缀 `国家分区同步失败：`；成功只清自己那行，不动 reload 留下的错误。手动触发见 `POST /api/v1/zones/sync`，端口页「国家分区」块也有「立即同步」。

## 出口端口怎么用（外部调用示例）

先在面板「端口」页建一条条目（例如端口 20001、模式 random、成员 3 个节点），再用这个端口：

```bash
# curl 走代理（random / chain 条目不需要账号）
curl -x http://<服务器IP>:20001 https://api.ipify.org

# sticky / specify 条目带账号：用户名和密码在面板「连接」里复制，或由 pick 返回
curl -x "http://账号:密码@<服务器IP>:20001" https://api.ipify.org

# python requests
python3 -c 'import requests;print(requests.get("https://api.ipify.org",proxies={"http":"http://<IP>:20001","https":"http://<IP>:20001"}).text)'

# 环境变量（git / pip / npm / curl 等命令行通用）
export http_proxy=http://<IP>:20001 https_proxy=http://<IP>:20001

# 按账号取一个出口：同一 key 在同一个端口条目内稳定选同一节点
curl "http://<IP>:8006/api/v1/pick?port=20001&key=账号ID" -H "X-Token: <token>"
```

面板「API」页有同款可复制示例（自动填当前地址与 Token）。

## 快速开始

```bash
./start.sh          # 首次会自动建 venv；服务起在 8006
# 打开面板 http://127.0.0.1:8006/ ，Token 见 .env
# 「导入」页两种方式：URL 订阅、文件挂载（填服务器上的路径）→ 自动重载
# 可以导入多份，按来源叠加；同一订阅重复导入是更新而不是新增
./stop.sh           # 连同 mihomo 子进程一起停
```

配置导入后自动做两件事：剔除用户配置里的入站声明（`port/mixed-port/socks-port/listeners`，源文件保留不动），注入本地监听口（7893 / 17990 / 探测口 7894）和端口条目的 listener，然后热重载（`PUT /configs?force=true`）。每次导入留档到 `configs/history/`，可一键恢复；留档有条数上限（默认 50，超出先删最老的），恢复一次也会新增一份留档（见下面「历史留档与上限」）。

### 只有两种导入方式，其他格式交给 subconverter

导入只剩 **URL** 与 **文件挂载（填路径）** 两种；面板上的粘贴框与文件上传已删除。

- **URL 抓取固定带 Clash UA**。订阅站常挂 WAF：同一个地址用 `curl` 拿 403/HTML 挑战页，带 Clash UA 才返回配置。
- **内容不是 Clash 配置时不硬解析**：HTML 挑战页、base64 订阅、v2ray/ss 分享链接会返回「这个文件不是 Clash 配置…」并且不写进合并结果。
- **可选接 subconverter**：把二进制放到 `bin/subconverter/subconverter/subconverter`（`./start.sh` 会自动起它，监听 127.0.0.1:25500），在 `.env` 填 `MPOOL_SUBCONVERTER=http://127.0.0.1:25500`。之后 base64 订阅与分享链接会自动转成 Clash 配置再导入。
- **本机转换器不走环境代理**：`MPOOL_SUBCONVERTER` 指向 `127.0.0.1` / `localhost` / `::1` 时，转换请求不读环境里的 `http_proxy`——本机服务没起来就该报 `Connection refused`，不该被代理改写成 `HTTP 502`；指向远端转换器时照旧走环境代理。
- **转换失败时回执会说是哪一步**：没配转换器 / 转换器连不上 / 回来的内容不是 Clash / 转出来超过 10MB，四种情况各给一句下一步（只有「没配」才让你去配 `MPOOL_SUBCONVERTER`）；失败回执带 `convert.reason` 与 `convert.detail`，`runtime/service.log` 也留一行（只写目标主机、原因与耗时，不写整条订阅 URL）。成功回执固定带 `"convert": null`。
- **「刷新」走同一个转换助手**：`/api/v1/sources/refresh` 拉到非 Clash 内容时也会先交给 subconverter，每条来源回执带 `convert`；导入时靠转换进来的 base64 订阅，刷新不会再报「配置根节点必须是映射」这种 YAML 错。
- **来源 id 按身份派生**：同名但地址不同的订阅各占一条；同一地址改名字重导仍是更新，id 不变。
- **导入期间先锁入口，结果留在导入区**：拉订阅/读文件最长 30 秒、10MB，点击后立刻禁用两个输入框与两个导入按钮，并在按钮旁写「正在拉取订阅 / 正在读取文件」；请求期间再点不会发第二个请求。成功回执写新增/更新、来源名、文件节点数、合并后节点数与这一轮 listener 重建结果，失败回执只留原因首行与重试提示——都放在导入按钮下面，不靠屏底 3.2 秒就淡出的 toast。

## 多来源叠加与分组

导入不再整体替换，而是**按来源叠加**：每个配置文件/订阅单独存一份（`configs/sources/<id>.yaml`，索引 `configs/sources.json`），合并结果写回 `configs/source.yaml` 供 mihomo 加载。

- **同一地址或同一内容 = 更新，不是新增**。先按订阅 URL 命中，再按内容 sha256 命中；每天刷新的机场订阅只占一条记录，节点不会重复堆积。
- **跨来源按内容去重**。指纹取节点除 `name` 外的全部字段，同一个节点换个名字重复导入只保留一份，端口条目里的成员也按名字去重。
- **每个来源自动生成一个 `[来源] <名称>` 分组**，外加一个 `汇总出口` 组装全部节点，面板上按组切换即可。
- **节点启停**：节点页行内「禁用 / 启用」按真实节点名走 `POST /api/v1/nodes/bulk`（合并行作用于该出口 IP 下全部真实节点）；面板已不再有勾选/批量启停/导出/清空勾选入口（item 210），`/api/v1/nodes/bulk` 与 `/api/v1/nodes/export` 路由为 API 兼容保留。停用整个来源（`sources/toggle`）会连同它的分组和规则一起摘掉。
- **节点级链式（item 207）**：节点页每行操作列新增「测速」「链式」（保留启停；item 221 起为 序号/节点/延迟/出口 IP/地理位置/状态/操作 7 列）。在「节点链式」块选目标与中转（目标 ← 中转，支持最多 4 跳）保存后，配置写入 `runtime/node_chains.json` 并在运行配置里给链上节点注入 `dialer-proxy`：该节点的单节点/全量/自动测速都是链式端到端延迟，引用该节点的 random/sticky/specify 端口条目与 `GROUP_PROBE` 也走链式；清除后恢复直连。端口条目 `chain` 模式仍按条目自己的落点+显式 `via`（`members`/`via` 字段语义不变），且**显式 `via` 优先于落点节点的节点级链式**；显式 `via` 自己有节点级链式时作为尾链。链式测速的路径只认内核 `GET /proxies` 读回的 `dialer-proxy`（`path_source=kernel`），读不到/不一致/超时/中转停用或删除/provider 无定义都明确报失败原因，不把直连当链式成功；禁用节点的链式配置保留为显式无效，节点从来源删除时剪掉配置。
- **订阅 cron 定时刷新 + 节点 diff（item 209）**：URL 订阅来源行可填/保存/清空 5 段 cron（`分 时 日 月 周`，支持 `*`、列表、范围、步长，周几 `0-7` 且 0/7=周日；**按服务器本地时区**；留空/清空=不定时更新；非法或永不匹配的表达式如 `0 0 31 2 *` 在保存/导入拉取前返回 400 可读原因且不落盘、不改原配置）。到点自动走与手动刷新相同的拉取/转换/合并/reload 路径（每轮只 merge/reload 一次、同来源 single-flight、失败保留上次成功内容并推进 `next_run`、停机错过的窗口不补跑）。刷新时按节点名做 diff：**新增**节点触发出口 IP/地理/经纬度分析（无延迟也分析，复用 item 206 的缓存与同 IP 复用规则），**删除**且已不存在于其他来源/合并池的节点清掉 `ipq.json` / `last_delays.json` / `disabled_nodes.json` / `node_chains.json` 中记录并落盘（不动端口条目与其他来源），**未变**节点不重分析、订阅未变不做无谓分析；多来源同批刷新时每个来源的 `diff.analysis` 只统计该来源本次新增，顶层 `diff.analysis` 为整批聚合；来源列表行显示 cron、下次执行、上次尝试/结果/错误与新增/删除/未变/分析摘要。文件挂载/粘贴来源不支持 cron。
- **停用来源后，指向它的规则自动剔除**。mihomo 遇到未知规则目标会拒绝整份配置，剔规则比改写成 DIRECT 更安全：流量落回末尾 MATCH 继续走代理，不会悄悄变成直连。
- **节点页延迟测试体验（item 221 / item 228）**：节点列前新增「序号」列（1-based，随显示顺序与测速重排实时更新；别名展开行不占序号）；设置页新增「测速并行数 `test_parallel`」（默认 8，范围 1-64，落 `runtime/settings.json`，旧文件缺键按默认）。「测速全部」从当前表格可见行从上到下入队（隐藏/禁用行不入队，合并行按组内全部真实节点测），按并行数真实并发逐行探测；触发后立即禁用按钮并显示进度，每行开始测时延迟格显示 spinner + 测速中（不显示旧延迟），完成一行实时重排为「有数值延迟按升序 → 未测/在测按队列顺序 → 超时/失败末尾并保留原因」，带行位移/入场动画（`prefers-reduced-motion: reduce` 降级为无动画但保留文字加载态）；表格滚动容器跟随在测节点（只滚容器，用户手动滚动后暂停跟随直到下次测速）。单节点测速复用同一套加载态/重排/动画/跟随；完成后保持最终顺序、刷新不闪回，用户点列头排序可显式改变顺序；测完按需对测出数值的节点调 `POST /api/v1/nodes/test {"nodes":[...],"analyze_only":true}` 触发 IPQ/地理分析。**item 228**：单节点测速后其它节点延迟保持可见（后端 `last_delays` 打底 + `cache` 覆盖同名、全量替换整批、删除/禁用/链式清除生效）；前端在测速完成且 `/api/v1/nodes` 成功取数后释放已完成会话覆盖、保留最终顺序锁，取数失败保留本地结果，进行中刷新不冲掉加载态。
- **节点页筛选**：节点页已移除「按来源」下拉；顶部关键词框过滤当前显示行，「只看可用」按服务端 `available` 过滤。来源管理与启停仍在「导入」页。
- **合并结果的名字与导入时刻会落盘**（`runtime/source_meta.json`）：面板「来源」那行写的是「合并 N 个来源 · 导入于 …（N 小时前）」，重启（每次上线都会重启）后照原样读回。时间只认两种证据——落盘记录（`ts_source: "record"`）与 `configs/source.yaml` 的 mtime（没有记录时，`ts_source: "file"`）；两者都给不出时刻时 `imported_ts` / `imported_age_s` 是 `null`，面板写「导入时间不明」，**绝不拿启动那一刻冒充**（写 0 会被读成「刚导入的」）。`size` / `sha256` 照旧按当前文件重算，那是内容不是时间。
- **来源一致性：启动自愈 + 事务回滚（item 210 退回修复）**：启动时核对启用且可读来源按合并规则得到的结果与现有 `configs/source.yaml`，不一致才重建并 reload（内容一致不重写 `source.yaml`、不改 `imported_at`）；启用来源文件 `missing`/`unreadable` 时不拿残缺合并覆盖现有配置；重建或 reload 失败回滚旧 `source.yaml`/`source_meta`/旧运行配置并继续服务。导入/刷新失败时来源记录、来源文件、`sources.json`、`source.yaml`、`source_meta` 与旧运行配置整体回到事务前，不留「来源页显示进了配置、节点表没有」的半套状态。

来源相关接口：

```
GET  /api/v1/sources                            来源列表（节点数 / 已载入 / 测出延迟 measured_count / 门限内可用 usable_count / 进配置 merged_count / file_state；每行带 cron/next_run/next_run_at/last_attempt/last_run/last_status/last_error/last_diff；envelope 带 delays_ts/delays_age_s、timezone 与 runtime_node_count/merged_total/count_diff）
POST /api/v1/sources/toggle {"id":"...","enabled":false}   停用/启用来源
POST /api/v1/sources/remove {"id":"..."}        删除来源（历史版本仍留档）
POST /api/v1/sources/refresh {"id":"可选"}      按保存的订阅地址重新拉取（只刷新有 URL 的；回执带调度字段与 diff/新增节点分析摘要）
POST /api/v1/sources/cron {"id":"...","cron":"*/30 * * * *"}  设置/清空 URL 来源 cron（cron 空串或 clear:true 清空；非法 400；非 URL 来源 409）
POST /api/v1/nodes/bulk {"nodes":[...],"disabled":true}    启用/禁用节点（面板行内启停走单节点/同 IP 组）
```

老部署升级后，启动时会把原有 `configs/source.yaml` 自动收编成一个来源，不用重新导入。

## 历史留档与上限（configs/history）

每次导入 / 刷新订阅 / 「恢复」都往 `configs/history/` 写一份**完整副本**（文件名
`YYYYmmdd-HHMMSS-<来源名>`）。这个目录在持久卷上，只增不减会把盘写满——而盘满之后
第一件坏掉的事是所有状态写盘（端口条目、设置都存不进），不是留档本身。所以：

- **条数上限默认 50**（`MPOOL_HISTORY_MAX_FILES` 可改）；**总字节上限默认关**
  （`MPOOL_HISTORY_MAX_BYTES`，单位字节，0 = 不限）。两者在 `.env` 或容器环境变量里配。
- **写完新留档之后清理**：按文件时间最老的先删，直到回到上限内；**刚写的那一份绝不删**。
  删不动（权限 / 只读盘）不会被吞掉：`add_source()` 的回执带 `history` 段
  （`written` / `file` / `write_error` / `kept` / `pruned` / `pruned_bytes` /
  `pruned_files` / `failed` / `reason` / `max_files` / `max_bytes`），日志一行
  `history: kept=… pruned=… pruned_bytes=… failed=… reason=…`。
- **留档写失败不把导入判成失败**：来源本体照常写盘，回执里 `written:false` + 原因；
  `failed` 非 0 表示这次留档或清理有问题（包括「新留档自己就超过字节上限，只能保留」）。
- **「恢复」本身也会新增一份留档**：恢复 = 把留档读出来再导入，导入就再留一份。
  这是一份真实发生过的导入记录（语义没有改），但面板与这里都把它说清楚。
- `GET /api/v1/status` 与 `GET /api/v1/config` 的 `history_usage` 给出：`count`、`bytes`、
  `oldest_ts` / `oldest_age_s` / `oldest_age_text`、`max_files` / `max_bytes`、
  `last_prune`（`ts` / `pruned` / `pruned_bytes`）。目录读不出来时 `count` / `bytes` /
  `oldest_*` 是 `null` + `error`，**不是 0 条**；每次请求都从盘上重算，不靠内存计数。
- 留档目录里的 `.prune-state.json` 是「最近一次清理」的记录（点文件），不算留档、也不进
  列表；删掉它只会让「最近一次清理」变成不知道，不影响留档本身。

面板「导入」页「历史版本」表上方直接写当前份数 / 字节、上限、超了先删最老的，以及
「恢复」会新增一份留档；表里只列最近 50 份。

## 分配 API

> `pick` 在 v2 里**只按端口条目成员选**，没有关键词/门限过滤：`keywords` / `max_ms` 这两个 v1 参数已从路由和 `pick()` 里删掉，**传了直接 400**（错误里会指路 `/api/v1/nodes`），不会悄悄忽略——旧调用方传 `max_ms=200` 却拿到一个 1500ms 的节点，比报错更难查。要按关键词/门限筛节点，用 `GET /api/v1/nodes`（`available: true` 就是门限内可用）。
- `GET /api/v1/pick?port=<端口>&key=<账号>`：在指定端口条目内选一个出口；`port` 不给时用第一个 enabled 条目。有 `key` 时用 `stable_index(key, len(members))` 稳定选节点；sticky 条目会记住账号→节点，新账号自动补进 listener。返回 `{"port","node","user","password","mode","sticky","proxy_url"}`；`proxy_url` 带凭据（`http://user:pass@host:port`），可直接喂给程序代理设置。**出手之前先问一句这个口上是谁在应答**（与「测通」同一个 SOCKS5 握手，见 `listener_state`）：`foreign`（别人的服务占着）/ `none`（listener 没建成）都说明这条端口根本不是我们的，直接 409、不给 `proxy_url`——`pick` 递出去的地址是程序真会拿去用的，以前这种情况下调用方只看到 200 加一个地址，于是把流量（sticky / specify 连代理凭据一起）交给了别人的服务；`unknown`（超时 / 判不了）照旧放行，不拿一次超时拦正常取路。还没加载过配置（`runtime_ok=false`）时不问：那时根本没有 listener 可言，那是「没查」而不是端口故障。
- `GET /api/v1/listeners[?budget=3]`：**给程序的证据入口**——一次问全「每个端口现在到底是谁在应答」，`{port, state, note}` 与 `portentries` 里的 `listener_state` 同一份判据（同一个 SOCKS5 握手）。聚合字段**分三个口径，别互相推**：`listener_ok`（**确认是本池在应答**的口数，只数 `state == ok`；`core_up: false` 时一个口都没问，给 `null` 而不是 0）、`listener_unknown`（**判不了**的口的端口号列表——连上不回话 / 超时 / 应答字节不认识，没有就是 `[]`）、`unchecked`（**这一轮没查**的端口，预算用完没轮到，`null` 状态，**不是健康**）；另有 `problems`（只圈 `foreign` / `none` 这两类确凿故障）。**不许拿 `count − len(problems) − len(unchecked)` 当确认口数**：`unknown` 既不在 `problems` 里、也不在 `unchecked` 里，这样减出来会把一个根本判不了的口算成「本池在应答」，机器读起来就是「全绿」。`unknown` 不报警（一次超时不该翻成故障），但也绝不算确认。为什么还要单开一条：面板看得见的每一处都已经会说真话，`pick` / 测通也都会先问，但一个**只看健康状况**的调用方（上线核对脚本、监控、自动化）以前没有地方问——`status` 只报条目条数，`/health` 只报进程活没活，两者都答不出「这三个口里有一个其实由别人的服务在应答」，它只能去 curl 那张给眼睛看的大表（要算组状态、成员、凭据、分区）。与面板那条的三点差别：只给这一件事；预算归调用方（`budget` 秒，夹在 0.5–10s，生效值回在 `budget_s`，非数字 400）；**只读**——不动条目、不落盘、不 reload、不写缓存。**现问现答不做缓存**：缓存只说明「上一轮有人查过」，拿它报警就是用旧结论替此刻的状态背书。`core_up: false` 时全部端口给 `null` 并进 `unchecked`（`listener_ok` 同时是 `null`）：内核没应答时每个口都会答「没人听」，照实报就成了「每条 listener 都坏了」，而真正的故障是内核没起来（`status.core_alive` / `/health` 已经在说那件事）。`skipped` 里是这一轮根本没生成的条目（`kind`: `disabled` / `out_of_range` / `via_dead` / `landing_dead` / `not_generated`，原因看 `reason`）——它们不进 `listeners`，否则会全报 `none`，把「停用」变成假故障。`/health` 故意不接这条：容器健康检查回答的是「进程还在不在」，一条口被别人的服务占着不该把整个容器翻成 unhealthy 触发重启，那是运维要看的告警。
- `GET /api/v1/portentries`：条目列表 + 每个条目当前实际状态（组是否存在、`alive`、`skip_reason`、`warn_reason`、`state`/`state_label`、`probe`、sticky/specify 的账号密码；envelope 带 `delays_ts`/`delays_age_s`——`alive` 数的是某一批测速里的数值，与节点表同一批）。`chain` 用三态表达可用性：`可用` / `慢但可用`（测速不达标但照旧拼 via，`alive` 仍是 1，原因在 `warn_reason`，且原因里写着那是**哪一轮测速**的结论——「via 偏慢：c（测速 timeout，门限 500ms；按 10 分钟前那次测速）」，给不出时点写「；不知道是哪次测的」，绝不把「不知道」写成「刚测的」）/ `实测不通`（「测通」明确失败且还新鲜，`alive` 0）；`skip_reason` 只表示「这条没生成」（如 `via` / 落点不在节点名单）。其余模式 `alive` 是成员里**有延迟结果**的个数（成员池的活跃度，**不是**「门限内可用」的个数，也不筛成员）。
  `members_active` / `dropped_members` 又是另一层口径：前者是**成员里还留在节点名单**的那些（面板「成员」列显示的就是 `members_active` 个数 / `members` 个数），被删掉的节点进 `dropped_members`；它只说明「这条条目还认得几个成员」，**既不是可用性、也不是 `alive`**——门限内可用看 `GET /api/v1/nodes` 的 `available`。
  `listener_ok` / `listener_state` 是第四层，问的是「这个口**到底由谁应答**」，别再合并成一句「运行中」：`listener_ok` 只说明内核把配置收下了（组出现在 `/proxies` 里）；端口被别的进程占着时内核照样回 204、只在 `runtime/mihomo.log` 打一行 `listen err`，所以面板会绿着说谎（NAS 上 21063 被 Home Assistant 占着就是这种）。`listener_state` 由服务端去那个口上做一次 SOCKS5 握手得出：`ok` 本池 mixed listener（回 `05 00` / `05 02`）、`foreign` 别人的服务在应答（回的不像 SOCKS5）、`none` 根本没人听（listener 没建成）、`unknown` 没问清（超时 / 回话不认识）、`null` 没查（停用 / 这一轮没生成 / 内核没应答）。`foreign` 与 `none` 都是证据确凿的故障，面板挂红点名、绝不说「运行中」，原因在 `bind_note`；`unknown` 与 `null` 是第三种「判不了 / 没查」——不报警（不挂红），也不许说「运行中」（那是对「本池 listener 在应答」的确认），条目表给中性短徽标「未核清」，`title` 说清「内核收下了配置（`listener_ok`），但口上是谁在应答没核清」。照这份证据改口的有三处，第三处是**用户的动作**：条目表状态列、分区表端口格、以及「连接」对话框——那条链路给出的是能直接粘进客户端的地址，`foreign` / `none` / 已停用时会在地址**前面**插一行 `# ⚠ …` 注释（复制出去也带着，粘进客户端还看得见）并挂红徽标；`unknown` / 没查不报警，但复制出去的文本里也留一行普通 `#` 注释说「这次没核清 / 没查到口上是谁」，别让地址读起来像已经确认。不给 `foreign` / `none` 那行 ⚠ 注释，前面的红徽标就白挂了：用户点「连接」把别人的口填进客户端，流量进的是对方的服务。
- `POST /api/v1/portentries/save`：新增/修改一条（端口就是身份）；端口越界、模式非法、成员不存在都返回 409。**新建**条目时还会先查这个端口有没有被宿主上别的进程占着（本池任何一条现有条目占着的口不算冲突），占了返回 409「端口 N 已被别的进程占用」，且不写盘、不动现有条目；改自己已有条目不受这条影响。
- `POST /api/v1/portentries/remove` / `toggle`：删除 / 停用启用一条（停用只是不生成 listener，配置保留）。**停用 → 启用**这一跳也要先查端口占用：停用期间那个口是空的，宿主上别的进程可以占走，占了照样 409 且条目留在停用态（不改表、不写盘）。国家分区自动条目（`auto_country` 非空）这三个写接口一律 409，改分区去设置页或 `zones/sync`。
- `GET /api/v1/zones`：国家分区当前状态（回执带 `delays_ts` / `delays_age_s`：成员数是按哪一次测速算的）——每个国家的阈值内成员数 / 节点总数 / 阈值 / 占用的端口，外加 `enabled` 与 `bindings`。`GET /api/v1/portentries` 里也带同一份 `zones` 块（面板一张请求画两张表），**只有那份带 `listener_state` / `listen_note`**：分区表与条目表画的是同一批口，证据从条目表顺过来（同一个口一轮只握手一次，不各探一遍、也不各分一份超时预算）。单独调这条路由时没有这份证据，两个字段是 `null` / 空串，面板按「没查」渲染、不报警。行的 `active` 只说「条目在、启用着、有成员」，与「这个口通不通」是两件事——后者看 `listener_state`（`foreign` / `none` 是证据确凿的故障，面板在端口格挂红徽标）。
- `POST /api/v1/zones/sync`：立即按当前延迟与设置重算一遍国家分区（自动测速跑完本来也会同步一次）。返回 `zones`（建了几条）、`removed`（哪些国家被停用）、`ports`（国家→端口）、`applied`；失败时 `ok:false` 且错误同时写进 `last_error`。**国家分区关闭时这条只清自动条目**（`zones: 0`）：开关的语义是「关掉就清干净」，不给预算——要预算用下面的 `zones/preview`。
- `POST /api/v1/zones/preview {"threshold_ms": 800}`：**只读预算**——按给定阈值（缺省用设置里的 `country_threshold_ms`；越界按设置页同一套 50-10000 校验，409）算会分几个国家、每国阈值内成员数 / 节点总数、会建几条自动条目、预计占哪个端口（`ports` 是国家→端口的映射，与 `zones/sync` 真的会用的那批一致）。**零写入**：不动 `port_entries` / `settings` / `country_bindings`，不调 `apply_port_entries` / `_save_port_entries` / `save_settings`，所以反复试阈值不会改线上分区。返回 `threshold_ms` / `enabled` / `zones`（`code`、`label`、`members`、`total`、`port`）/ `entries` / `ports`。面板「端口」页「国家分区」块的「预览」按钮走这条。
- `GET /api/v1/chains/suggest?limit=N`：**链式推荐**——对超时或「链式能变快」的节点，按 `估算总延迟 = 中转延迟 + 大圆距离/100km/ms + 60ms 握手` 排序给出**最多**前 3 个中转（中转池里可用中转不足 3 个时某行实际更少）。位置优先用实测出口 IP 的经纬度，没有就按节点名里的地区码（`AE-slow`、`JP-…`）取国家质心。估算只是排序依据，真实值要用「测通」打一次。**回执把「一共多大」「这次取了哪一段」「没列出的各是什么原因」分开报**，四个数都别读成全部：`alive` 是**有测速数值的节点数**（超门限的也在里面，**不是**中转数）；真正当候选的中转只有其中延迟最低的 `TRANSIT_POOL`（20）个——`transits_used` 是那个池的大小，第 21 快的节点哪怕地理上更近也不会出现在任何候选里；`needing` 是**截断前**需要救的节点数（超时 + 超门限），其中没进 `targets` 的按原因另计：`skipped_no_geo`（猜不出位置）、`no_candidates`（猜得出位置但中转池里一个候选都排不出）、`not_improved`（慢节点链式只会更慢被筛掉）；`shown` 是这次 `targets` 实际几条（受 `limit` 截断，路由默认 10、面板请求 12）。**受 `limit` 截断的量 = `needing - skipped_no_geo - no_candidates - not_improved - shown`**，面板按这四种原因分开说，不再把 `needing - shown` 合成一个差。`candidates_min` / `candidates_max` 是这次列出的各行**实际**给了几个候选（一行都没列出时两者都是 `null`）：`CANDIDATES_PER_TARGET`（3）只是上限——旧字段 `candidates_per_target` 已删除，别把常量当实际；估算值只做排序，真实值仍要 probe。
- `POST /api/v1/chains/apply {"pairs":[{"target":"节点A","transit":"节点B"}]}`：按推荐批量建链式条目，端口取范围内空闲的第一个；建完照样用 `portentries/probe` 打真实延迟。
- `POST /api/v1/chains/probe {"target":"节点A","transit":"节点B"}`：**一次性链路实测**（item 162）——手动指定「目标经中转」，临时下发一条链路给内核、从控制口 `GET /proxies` 读回**真实生效的 `dialer-proxy`** 并测一次延迟，用完删掉临时配置、重载回原配置；**不建端口条目，也不写 `runtime/port_entries.json` / `configs/sources.json`**（用例钉住前后 sha 不变）。请求里目标/中转都必须是当前池里存在且未停用的节点，否则 400；可受理但测不了的四种状态走 409 且原因首句可读：`目标没有测速值`（从没进过任何一轮测速；上一轮记成 timeout 的目标**允许**，链式实测正是要救它）、`中转不可用`（没有数值）、`内核不可用`（运行时未就绪 / 控制口连不上 / 读不到 `/proxies`）、`配置拒绝`（内核没收下临时配置、或目标由 `proxy-providers` 提供没有可复制的字段）。回执 `ok:true` 只表示请求被执行完，链路通没通看 `reachable` / `status`；`latency_ms` 走与 `refresh_delays()` 同一个 `/proxies/<name>/delay` 实现、URL 取设置里的 `test_url`、超时同公式 `min(3000, max(1000, max_ms*3))`；`path` **只来自内核回执**（从临时代理的 `dialer-proxy` 顺链读，最多 4 跳），内核没给就是 `path:null` + `path_source:"kernel-missing"` + `path_note` 明写「内核没给路径」，**绝不拿请求里的中转拼一条**；内核回的拨号与请求不同时按内核写并在 `path_note` 说明。`temp` 回执写明临时代理名、是否下发给内核、临时配置文件删没删、原配置重载回没回（清理失败也照实报 `restore_ok:false`，不盖住测量结果）。一次实测的对外上限是 `max_s:30`（探活 1s + 两次配置重载各 8s + 读 `/proxies` 5s + 测速 HTTP 最长 8s），超时按失败报；面板「端口」页「链式推荐」旁的「手动链路实测」块与每行的「实测这条」都走这条接口，结果留在页面上（通：实测延迟 + 实际路径；不通：原因首行，全文进 `title`），不是 toast。
- `POST /api/v1/portentries/probe {"port": 20001}`：**测通**——从本机经这条条目真打一次请求（`https://ifconfig.me/ip`），返回实际出口 `ip` 与 `ms`；条目在听不等于能用（成员全超时、链式的 `via` 挂了、凭据配错都一样表现为「端口通」）。sticky / specify 的 listener 要账号密码，不传 `user`/`password` 时后端自动用条目自己的账号（sticky 取第一个已有账号，specify 取 listener 给第一个成员发的用户名），返回里带用了哪个 `user`；random / chain 不带凭据。条目不存在或已停用返回 409。**打之前先问一句这个口上是谁在应答**（与 `GET /api/v1/portentries` 同一个 SOCKS5 握手）：`foreign`（别人的服务占着）/ `none`（没人听，listener 没建成）都说明这条端口根本不存在，直接按故障回（`error` 就是那句人话解释，`listener_state` 带上判据），**不再往别人的服务上发 CONNECT**——以前这一步会把对方的 `400 Bad Request` 报成「这条链不通」，让人去换节点，诊断方向整个错掉；判不了（`unknown`，超时等）照旧真打一次，不拿它拦正常测通。每次结果都记进该条目的 `probe`（最近一次，内存里），返回里带 `listener_state`，并直接决定 `chain` 条目的第三态：新鲜的成功 → `可用`，新鲜的失败 → `实测不通`（600s 内有效，原因里写的是「端口上是谁在应答」而不是一句 `URLError`），过期退回测速口径。面板把这次的结果留在该条目行里（通：出口 IP + 耗时 + 账号；不通：原因首行，全文进 `title`），并在条目未生成 / 已停用 / 内核不可用时禁用「测通」、在 `title` 里写清前提。
- `POST /api/v1/nodes/disable {"node": ..., "disabled": true}`：**禁用/启用节点**——禁用后该节点从运行配置里剔除：不再是可选出口、也不属于任何端口条目，但配置里保留，随时可重新启用。按名字持久化到 `runtime/disabled_nodes.json`，重载与重启后沿用；`disabled:false` 重新启用。返回 409 表示节点不存在，400 表示缺少 `node`；全部节点被禁用会被拒绝（至少保留一个）。
- `POST /api/v1/nodes/chain {"node": "<目标>", "via": "<中转>"}`：**配置/修改节点级链式**；`{"node": "<目标>", "via": "", "clear": true}`（或 `via` 空）清除。目标/中转必须是当前存在且未禁用的节点；目标=中转/成环/超 4 跳/缺字段 400，不存在/停用/由 `proxy-providers` 提供无定义 409；写盘失败记入 `status.state_write` 并回滚，重载失败也回滚并报原因；成功后立即 reload 生效。写入 `runtime/node_chains.json`（`{"chains": {目标: {"via": 中转, "updated_ts": ...}}}`），不修改 `port_entries` 的 `members`/`via`。
- `POST /api/v1/nodes/export {"nodes": ["节点A", "节点B"], "filename": "..."}`：**按给定名单拆分导出配置**——把选中的节点拆成一份独立 clash 配置（`proxies` + 一个 `PROXY` 选择组 + `MATCH,PROXY`），供**别的 pool** 导入使用。导出内容**不含**本 pool 的入站声明（`listeners` / `port` / `mixed-port` 等）与 `POOL-*` 组，避免导到别处撞端口或指向不存在的节点。节点名按传入名单顺序保留、重复自动去重；名字不存在直接 409（不静默跳过，否则会导出一份「少一个节点」的配置）。源配置只有 `proxy-providers` 时无法按名字拆分，返回 409 并说明原因。面板已无导出入口（item 210）；该接口为 API 兼容保留、可直接调用。
- 面板「重载配置」= 重新读合并来源、按条目重建全部 listener 并热重载（测速缓存清空）。回执里除了 `nodes` / `port_entries` 还带两类「别让重载成功这句话说谎」的证据：
  - `skipped_entries`（这条为什么没生成）：面板 toast 有条目没生成时写「重载完成：N 节点 / M 个端口条目，另有 K 条没生成（端口：原因）」并标红——否则三条条目没生成两条，用户从 toast 上看是「重载成功」。跳过「已停用」：停用是用户的选择，不是失败。
  - `listeners`：**重载之后逐个端口问一句「这个口上到底是谁在应答」**（与 `GET /api/v1/portentries` / `pick` / 测通同一个 SOCKS5 握手判据），每条是 `{port, state, note}`。`state` 取 `ok` / `foreign` / `none` / `unknown` / `null`（预算用完，这一轮没查——**别读成健康**）。`listener_problems` 只圈 `foreign` 与 `none` 这两类确凿故障。为什么要这一步：reload 是唯一拆掉重建全部 listener 的操作，而「配置被内核收下了」不等于「这个口由本池应答」（端口被占时内核照样回 204，只写一行 `listen err`），重载这一刻恰恰是最可能 bind 失败的时刻。探测在**锁外**做（握手是网络 I/O，占着 `_lock` 会挡住 reload / 测速 / 建条目），失败不抛（加证不是前置条件），第一次问不准时隔 `0.2s` 再问、最多 3 次（重载窗口里 listener 还没起来是正常的，不许报成故障）。面板 toast 因此会写「重载完成：… 但 1 条端口上不是本池在应答（22003：别人的服务占着）」并标红。
  - `entry_reasons` 与 `delays_ts` / `delays_age_s`：前者是「这条为什么不是纯绿」（`via_slow` / `landing_slow` 这类**测量结论**），后者说明那批延迟是**哪一轮测速**的。原因文字里自带时刻（「…测速 timeout，门限 500ms；按 10 分钟前那次测速」，给不出时点是「；不知道是哪次测的」），回执再带一次整批的时刻：程序读回执时才不必把这句 timeout 当成此刻的事实——换订阅、重启、几小时不测速之后，同一句话可能早就不成立。同一份回执里的提示与时刻出自**同一次读取**（`_visible_delays_with_ts`），与 `portentries` / 节点页那一批数是同一份。

鉴权三选一：`Authorization: Bearer <token>` / `X-Token: <token>` / `?token=`。设了 `MPOOL_TOKEN` 时面板打开先要求输入 Token，`GET /api/v1/auth` 校验通过才进入；没设时直接进面板（见下）。输错当场提示，不再出现「进去了但满屏报错」的情况。

**鉴权现在到底算不算数，面板会说出来。** `GET /api/v1/status` 的 `auth` 段与 `GET /api/v1/auth`
回执带同一份结论（服务端 `auth_state()` 一处判据，面板不重判）：

| `.env` 里的 `MPOOL_TOKEN` | `required` | `weak` | 含义 / 面板表现 |
|---|---|---|---|
| 留空 | `false` | `true` | **不鉴权**：同网段内任何人都能改端口条目、设置、重载、导入订阅。面板不再先要 token，直接进面板，并在所有页上方挂一条红色横幅 |
| `changeme`（`.env.example` 的示例值，大小写不敏感） | `true` | `true` | 这个值写死在公开仓库里，**等于没有 token**；输进去能进，但红色横幅会说明 |
| 自己设的强 token | `true` | `false` | 正常鉴权；没有任何横幅（空态不放假警报） |

没设 token 时面板不再弹登录层：`boot()` 先**不带 token**调一次 `/api/v1/auth`，200 且
`auth_required:false` 就直接进面板；401 才显示登录层。`weak` 只负责「说清楚」——`_authed`
的强制行为没改（留空仍然放行）。「没 token 就拒绝启动 / 拒绝请求」是行为变更，会打断现有部署，
不在这一轮里。

```
GET  /api/v1/pick?port=20001&key=account-42  在该端口条目内稳定选一个节点（返回 user/password/proxy_url；不接受 keywords/max_ms，传了 400；那个口上不是本池内核时 409，不给地址）
GET  /api/v1/assign?port=20001&key=account-42  pick 的兼容旧名，参数和返回完全一样
GET  /api/v1/portentries                     端口条目列表 + 范围 + 当前状态（含 zones 块；每条的 members_state / members_missing / repair_available）
GET  /api/v1/listeners[?budget=3]            每个端口现在是谁在应答（listener_ok 只数 ok = 确认；listener_unknown 是判不了；unchecked 是没查；problems 只圈确凿故障；别拿 count−problems−unchecked 当确认数；只读）
GET  /api/v1/zones                           国家分区状态（每国成员数 / 阈值 / 端口 / 绑定）
POST /api/v1/zones/sync                      立即重算国家分区（自动测速后本来也会跑；关闭状态下只清自动条目）
POST /api/v1/zones/preview {"threshold_ms":800} 只读预算：该阈值会分几个国家 / 各几条成员 / 占哪些端口（零写入）
POST /api/v1/portentries/save                新增/修改一条（越界 409；新建时端口被别的进程占着 409）
POST /api/v1/portentries/remove              删除一条（配置不保留）
POST /api/v1/portentries/toggle              停用/启用一条（停用只是不生成 listener，配置保留）
POST /api/v1/portentries/probe {"port":20001[, "user":账号]} 测通：先问这个口上是谁，再真经它打一次，回出口 IP、耗时与用的账号；不带 user 时 sticky/specify 默认取第一个账号，random 结果明说本条目不区分账号
POST /api/v1/portentries/repair {"port":20001} 显式重挑一条手写条目里已不在池里的成员（只补缺的；sticky/specify 的账号映射变化逐条进回执与日志；内核没就绪 / 名单没建立时 409——不把「没加载」当成员失效）
GET  /api/v1/nodes[?keywords=&dedupe=1|0]   节点列表（出口 IP/地理/标签/可用；回执带运行时实际 node_count；每行顶层带实测 lat/lon/ip_ts/info_ts，quality 里的旧字段仍兼容；dedupe 默认 1，按出口 IP 合并）
POST /api/v1/nodes/test {}                   立即全量测速（超时=max_ms×3；回执给 total/measured/usable 三个口径——count 是有键的节点数，超时也在里面）
POST /api/v1/nodes/test {"node":"名字"}      单节点测速（或 {"nodes":[...]} 指定名单；{} 仍为全量兼容；走链式节点的端到端延迟并回 chains 证据；scoped 按 settings.test_parallel 受控并发，同范围共享，全量/配置变更冲突 409）
POST /api/v1/nodes/test {"nodes":[...],"analyze_only":true} 只对指定节点跑出口 IP/地理分析（不重测，测速全部结束后按需调用）
POST /api/v1/nodes/chain {"node":"名字","via":"中转"}  配置节点级链式（via 空或 clear:true 清除；写盘/reload 失败回滚）
POST /api/v1/nodes/disable {"node":"名字","disabled":true}  禁用/启用节点（重新启用传 false）
POST /api/v1/nodes/export {"nodes":["名字1","名字2"]}        拆分导出独立配置（给别的 pool 用；API 兼容保留，面板无入口）
GET  /api/v1/status                          运行状态（含 port_range / port_entries / core_alive / last_auto_test / core_health / auto_health / logs / history_usage / state_write / process：started_ts·started_age_s / auth：required·weak·reason；source：name/size/sha256 + imported_ts/imported_at/imported_age_s/ts_source；cache_* 四个口径 + cache_ts/age/stale：usable≠measured）
GET/POST /api/v1/settings                    max_ms / keywords / ttl_s / test_url / auto_test_s / test_parallel（测速全部并发上限，默认 8，1-64）/ country_zones / country_threshold_ms / country_bindings（POST 回 zone_sync：改分区设置会当场重算自动条目，没动分区设置时是 null）
GET  /api/v1/config                          当前来源元信息 + 最近 50 个历史版本（history_usage：份数 / 字节 / 最老一份 / 上限 / 最近一次清理）
POST /api/v1/config/import_url {"url":"...","cron":"..."}   按订阅地址导入（可选 cron，非法或永不匹配 400 不拉取不落盘；叠加为来源，同源更新不新增）
POST /api/v1/config/import_path {"path":"..."} 按本机文件路径导入（同样叠加为来源）
GET  /api/v1/auth                            校验 Token：过了才返回 ok / auth_required / required / weak / reason / 节点数（面板进门用；鉴权结论与 status.auth 同一处）
GET  /api/v1/local                           本机节点信息（端口 / uuid / 订阅地址 / vmess 链接 / clash 片段）
GET  /api/v1/sources                         来源列表（节点数/进配置/测出延迟/门限内可用/文件状态 + cron/next_run/last_* + delays_ts/age：这批数字是哪次测速的 + timezone）
POST /api/v1/sources/toggle | remove | refresh   停用/删除/刷新来源
POST /api/v1/sources/cron {"id":"...","cron":"* * * * *"}  设置/清空 URL 来源的 cron 定时刷新（空=不定时；非法/永不匹配 400；非 URL 来源 409）
POST /api/v1/nodes/bulk {"nodes":[...],"disabled":true}      启用/禁用节点（面板行内启停走单节点/同 IP 组；API 兼容保留）
POST /api/v1/reload                          重新注入并热重载
POST /api/v1/history/restore {"file":"..."}  恢复历史版本（这次恢复也会新增一份留档）
```

## 内核看护（面板是内核的父进程）

`start.sh` 只起面板，mihomo 内核是面板自己拉起的子进程。内核被外部杀掉、崩溃或重启机器后的那一段，原来的行为是：**面板继续报 `runtime_ok: true`**，只有 `mihomo_pid: null` 露马脚，日志里每 30 秒一行 `connection refused`，用户看到的却是一个"正常"的面板（2026-12-11 实测：内核 22:48:33 退出，`/api/v1/status` 到 23:00 仍报绿）。

现在的行为：

- `GET /api/v1/status` 每次都探一次控制口：`core_alive` 是这次探测的结果，`runtime_ok` = 上次加载成功 **且** 内核此刻还在应答。内核没了就回 `runtime_ok: false` + `last_error`（如 `内核未运行（127.0.0.1:9095 连不上）`）。
- 后台线程每 5 秒看护一次：内核应答消失就重新拉起 mihomo 并重新载入 `runtime/config.yaml`，日志写 `core lost: ...` / `core restarted: mihomo pid=N，已重新载入 config.yaml`。
- 重启失败按指数退避（10s → 20s → 40s → … 上限 5 分钟一次），不会每 30 秒刷一行日志。没导入过配置时不看护（内核本来就不该在）。
- 自动测速连不上内核时同样退避（30s 起，上限 5 分钟一次）。
- **这条路上的四件事都在 `status.core_health` 里**（面板「运行状态」卡读它）：`failures` / `last_fail` / `last_fail_age_s` / `retry_in_s` 说「已经连续失败几次、为什么、多久后再试」——以前它们只进 `runtime/service.log`，面板永远只写一句「内核已退出·自动重启中」，「正在好转」和「一直在失败」在卡上长得一模一样；`restarts` / `last_restart_age_s` 说面板自己拉起过几次。
- **拉起成功 ≠ 端口都回来了**：重启会把全部 listener 拆了重建，口在这几秒里被别人抢走时内核照样回 204、只在 `runtime/mihomo.log` 打一行 `listen err`。所以拉起来之后跟 `reload` 一样逐口问「这个口上是谁在应答」，结果记进 `core_health`（`checked` / `listeners_count` / `listeners_ok` / `listener_unknown` / `listener_problems` / `listener_unchecked` / `listeners_age_s`）。`listeners_ok` 是「确认是本池在应答」的口数，口径**只数 `state == "ok"`**；另外两类单独给、不算确认：`listener_unchecked`（`state=None`，没查到）与 `listener_unknown`（`LISTENER_UNKNOWN`：连上不回话 / 超时 / 回的字节不认识——服务端不据此报警，口号列表）。`checked: false` 时 `listeners_ok` / `listener_unknown` 都是 `null`；面板那句「N 个口确认是本池在应答」只照抄 `listeners_ok`，并把「另有 M 个口没查到」「另有 K 个口判不了」分开说，不自己拿 `listeners_count` 去减。同样的核对也接到了**开机那次 `reload`** 上（`check_kind: startup`）——它是每次上线都会发生的那次重建，回执以前拿到就扔。`checked: false` 是「没核对成」（探测自己出错），与「核对过、都没问题」（`checked: true` + `listener_problems: []`）必须分开读；`status` 里给不出时点时一律 `null`，绝不写 0。
- **「本进程」的起点**：`status.process` 给 `started_ts`（`Pool` 构造时取一次 `time.time()`）与 `started_age_s`（`_age_since`，与 `core_health` / `logs` / `state_write` 同一把尺）。`core_health.restarts` / `logs.rotations` / `state_write.failures` / 这次启动读不出来的状态文件都是**进程内**计数；没有起点时 3 次/10 分钟（内核在崩溃循环里）与 3 次/5 天（偶发）在面板上一模一样。面板五处「本进程 / 这一次启动」都指向同一个起点（运行状态卡、日志行、状态文件横幅、写盘失败横幅，以及纯度行「这个进程启动前刷的」）：重启那句写「这次启动于 14:32（3 小时前），自那以来面板自动拉起过内核 3 次」，`restarts == 0` 时写「自 14:32 这次启动以来，面板没自动重启过内核」，纯度行写「早于 14:32 这次启动（3 小时前）刷的」。`process` 缺失 / `started_ts` 为 `null` 时分别说「这个服务端没给进程起点」/「服务端不知道这次进程是哪一刻起的」，**绝不写 0 秒前 / 刚启动**；年龄由面板按 `started_ts` 现算，跟着整页那个 10 秒 tick 变长（不另起定时器）。

## 内核日志（有上限、会轮转）

`runtime/mihomo.log` 是内核的 stdout/stderr，面板在 `ensure_running()` 里把它交给子进程
后就不管了。以前它是**只增不减**的：全仓库没有轮转 / 截断 / 上限，而 `runtime/` 是持久
卷——没人按按钮删它。盘写满之后**第一件坏的事是所有状态写盘**（端口条目、设置、订阅
索引的 `.tmp` 写不进去），日志本身反而还在。现在：

- **上限**：`CORE_LOG_MAX_BYTES = 8 MiB`（常量在 `mihomo_mgr.py`），超过就轮转；没超时
  一个字节都不动。
- **轮转 = copytruncate**：从文件尾只读最后 `CORE_LOG_KEEP_BYTES = 1 MiB`，只留完整行
  （截断点上那半行丢掉），按 `.tmp` + `fsync` + `os.replace` 写成 `mihomo.log.1`，
  **replace 成功之后**才把 `mihomo.log` 截成 0。内核不需要重开 fd（`O_APPEND` 从 0 继续写）。
- **copytruncate 的诚实**：「读尾部」到「截断」之间内核新写进来的字节也会被一起截掉，
  所以 `truncated_bytes` 记的是**截断那一刻的文件大小**——即这一次**从 `mihomo.log` 上
  截掉多少**。它不是「从盘上消失了多少」：截掉的字节里最多 1 MiB 就在 `.1` 里；也不是
  「还能查到多少」：`.1` 每次轮转都会被覆盖，更早那一轮的尾部已经不在了。面板措辞里
  不出现「丢」字。
- **失败不静默**：`.1` 写不进去（权限 / 盘满）时**原文件保持完整**，原因进
  `status.logs.mihomo.error`，面板那一行标红写出来；轮转失败不会让看护线程退出。
- **什么时候查**：`ensure_running()` 真 `open` 之前一次（那一刻没有写者，最安全）；
  `_supervise()` 里 ≤ 60 秒一次（平时只 `os.stat`），并且放在 `core_alive()` 那几个
  early return **之前**——内核好好跑着、日志一直涨才是最需要限流的场景。**`status()`
  绝不轮转**：GET 只读。
- **证据**：`status.logs.mihomo` 给 `path` / `exists` / `size_bytes`（读不出来是 `null`
  并带 `error`）/ `size_text` / `cap_bytes` / `keep_bytes` / `rotations`（本进程）/
  `truncated_bytes` / `truncated_text`（**本进程累计从 `mihomo.log` 上截掉的字节**，
  含随后写进 `.1` 的那段；不是「丢了多少」也不是「还能查到多少」）/
  `last_rotate_age_s` + `last_rotate_source`（`process` / `file` / `""`）/
  `rotated_file`（`name` / `bytes` / `bytes_text` / `age_s`，只有最近一次）/
  `error`。本进程没轮转过但盘上有 `.1` 时 `last_rotate_source: file`、时点取 `.1` 的
  mtime——**证据不因重启消失**，面板不会因此说「还没轮转过」。给不出的时点一律 `null`，
  绝不写 0。
- **面板**：「运行状态」卡下面一行小字（`logCardText(logs)`，纯函数、门禁真跑），例如
  `内核日志 3.2 MB / 上限 8.0 MB（本进程轮转过 1 次（自 14:32 这次启动起），最近 3 分钟前，从日志文件上截掉 8.0 MB）；mihomo.log.1 留着最近一次轮转的尾部 1.0 MB（2 小时前）`；
  可见行里起点只给时刻（「（自 14:32 这次启动起）」），不带年龄——这句话后面紧跟着
  「最近 3 分钟前」，两个年龄挨在一起既像重复又读不出哪个修饰哪个；起点的年龄
  （「起点 14:32，2 小时前」）放在同一行的 title 里。状态文件横幅 / 写盘失败横幅同理：
  可见文字只给起点时刻，年龄进 title。
  `.1` 那句两个分支都有（本进程没转过、只有上一轮留下的 `.1` 时说「进程重启前轮转过」）；
  旧服务端没有 `logs` 字段时说「不知道内核日志多大」（不写 0 MB），轮转失败时标红+
  写原因。
- **容器日志**：两份示例 compose（仓库根与 `deploy/nas/`）都对面板 stdout/stderr 封了
  `json-file` 的 `max-size: 20m` / `max-file: 3`——面板日志按天写满磁盘是部署机经典事故。
  内核日志不在这条路上，它在 `runtime/mihomo.log`，由面板自己轮转。
- **`runtime/service.log` 不轮转**：那是 `start.sh` 的 shell 重定向 fd（`nohup ... >>`），
  面板改名/截断只会让 shell 继续写旧 inode；生产用 docker / systemd 时根本不写它
  （容器日志走上面的 `logging`，systemd 走 journald）。因此 `start.sh` 与
  `deploy/mihomo-pool.service` 这一轮一个字都没动。

## 门限与关键词
- **门限 `max_ms`（默认 500ms）只管一个判据：「可用」= 未停用且延迟 ≤ 门限。** 它真正影响三处：
  1. 节点页「状态」列（以及「只看可用」过滤）——判据见 `node_availability()`；
  2. 自动链式取路（`resolve_path()` / `_ensure_path_proxy()`；v1 文档里的 `_auto_path` 早就不存在了）：直连延迟 ≤ 门限就直连，否则找中转，**中转自己也必须 ≤ 门限**；
  3. 链式推荐（`suggest_chains()`）的默认目标延迟（`target_ms` 没给时取 `max_ms`）：≤ 门限的节点视为「本来就够快，不需要救」。
  **不影响**：端口条目的成员（成员由你在条目里选的节点决定，不按延迟筛——手写条目不看门限是既定设计）、`/api/v1/pick`（v2 起只按条目成员选，没有 `keywords`/`max_ms` 参数）。
- **「有测速数值」≠「可用」**：测速超时的节点记 `"x"`，没有延迟数值；拿到数值（`delay_ms` 是整数）只说明「测出来了」，其中还有超过门限的那一批。
- **节点页的「状态」列**：未禁用、延迟存在且 ≤ 门限才显示「可用」，其余显示「超时 / 未测 / 已停用 / 未判」。
  **「延迟」那一列的绿/红也是这句话的结论**，只照抄服务端给的 `availability`（面板不再按 `delay_ms <= max_ms` 自己判一次）：回执少了判据时这一格只给数字、不上色，判不了就不替服务端下结论。
- **节点页精简后的列**（item 210；item 207 操作列加测速/链式；item 221 节点列前加「序号」，共 7 列）：**序号 / 节点 / 延迟 / 出口 IP / 地理位置（国家 · 城市 + 经纬度）/ 状态 / 操作（测速、链式、行内启用/禁用）**。已移除勾选列、导出/批量启停/清空勾选按钮、按来源下拉，以及类型、标签、最短路径、纯度、关键词列；概览地球仪不动。经纬度优先取 `/api/v1/nodes` 每行顶层实测 `lat` / `lon`（item 206；旧服务端缺字段时回退 `quality.lat` / `quality.lon`；缺字段显示「未定位」与原因、无地理情报显示「—」，不拿国家质心或节点名编造），位置列 `title` 同时写出口 IP、纬度/经度与情报年龄。配置了链式的节点延迟格标「链式」，`title` 写内核读回路径与来源；失败显示原因，不显示成直连成功。
- **节点页计数与运行时一致**：`共 N 行 · M 个节点` 里 N 是当前 `/api/v1/nodes` 合并后的表格行数，M 是**运行时实际可操作的节点数**（`/api/v1/nodes` 的 `node_count`，与 `dedupe=0` 行数、`status.node_count` 同源）；禁用节点仍计入 M，按出口 IP 合并只减行数不减 M。正常时它与来源页「进配置」合计一致；不一致时明确写出差异（如 `23 个节点 · 来源进配置合计 298（差异 275，未进运行时）`），不把未合并进 `source.yaml` 的来源合计当成节点数展示。缺运行时字段/来源回执缺字段写「未知」、请求失败写「没取到」、首次加载写「正在读取节点数…」，都不写 0；导入/刷新/启停来源/恢复历史后经 `loadSources` 重画计数（恢复历史还会重取历史与节点列表），进入/刷新节点页经 `loadNodes` 重取；渲染不触发额外 IP 分析。
- **来源页两列**：`GET /api/v1/sources` 每条的三个数别混——
  `node_count`（来源里的节点数）、`measured_count`（**有测速结果**：拿到整数延迟的节点数，测速超时的不算）、
  `usable_count`（其中**未停用且延迟 ≤ `max_ms`** 的节点数，与节点页「状态」列同一判据）。
  `alive_count` 是 `measured_count` 的老字段名，只为兼容保留，**不能当可用数读**：
  2026-12-12 的线上快照是 `node_count=307、measured_count=64`（老字段 `alive_count` 同值），同一时刻 `max_ms=500` 下真可用只有 **2**——
  以前这一列就叫「存活」，会被读成「可用 64」。面板现在显示「测出延迟 64 / 门限内可用 2」两列，`title` 各写各的口径。
  **这两个数还是「某一轮测速」的结果**：回执同时给 `delays_ts` / `delays_age_s`（与节点页同源同刻——两边都只读 `_visible_delays_with_ts`，各挑一份就会出现「节点页说未测、来源页把它算进测出延迟」），面板把时间写在提示行与两列 `title` 里；服务端给不出时点时为 `null`，面板明写「不知道这批数字是哪次测的」，绝不拿页面时刻冒充（线上每次上线都重启，重启后到首轮测速之间用的正是上一个进程落盘的那批数）。
  **来源页还多两格证据**：`merged_count` 是这条来源里实际进了合并配置 `source.yaml` 的节点数，差额按 `skipped_count` 与 `duplicate_count` / `name_conflict_count` / `invalid_count` 给出，`skip_reason` 是第一条原因（指纹重复 / 同名 / 缺 `type`）；面板「进配置」格写合并数，有差额时再写「少 N」，完整原因在 `title`。
  `file_state` 是来源文件状态：`ok` / `missing`（文件没了）/ `unreadable`（YAML 解析失败、根节点不是映射、`proxies` 不是列表）。**读不到时 `node_count`、`loaded_count`、`measured_count`、`usable_count`、`merged_count`、`skipped_count` 全是 `null`，不是 0**；面板写「—」并给出「来源文件读不到（导入记录还在，N 个是上次的）」与重新导入的修复动作。0 会被读成「文件里没有节点」，与文件没了/读不懂是两件事。
  **订阅地址默认脱敏**：完整 URL 里有 token，默认只显示 `scheme://host/…?***`（路径与 query 掩掉），完整地址只能点行内「显示完整地址」在下一行展开、复制也只从展开块里点；默认视图与任何 `title` 都不放全文。
- **节点页关键词**：节点页已移除关键词列（item 210）；顶部关键词框过滤当前显示行，`/api/v1/nodes` 仍带 `match` 标记（空关键词时对谁都为真，面板不再显示该列）。
- **按出口 IP 合并**（默认开）：同一出口 IP 的多个节点名合并成一行，节点列标「别名 N」，悬浮或点开可看全部名字；
  延迟、代表名与「测没测过」都只从**启用的**别名里取（组内最优），行内启停仍按真实节点名执行（合并行作用于组内全部真实节点）；关掉开关即逐节点视图。
  **停用的别名不参与**：它早就不在测速名单里（`refresh_delays()` 只测 `node_list`），手里那个延迟是停用之前的数——拿它当整行的延迟，就会出现「延迟 100ms、看着在门限内」而「状态」列说超时（判据要求组里有未停用且达标的行）。整组都停用时仍给组内最优（可用性写 `disabled`，状态列写「已停用」）。
- **关键词**：逗号分隔（中英文逗号都行），**命中任一**即匹配，大小写不敏感。节点页顶部关键词框用于过滤当前显示行；API 的 `match` 标记仍按 `keywords` 计算，**不参与 `pick`**。
- `ttl_s`（默认 30s）作为既有设置保留兼容；可见延迟不再按 ttl 丢掉旧节点（`last_delays` 打底 + 本轮 `cache` 覆盖同名，scoped 补测不清其它节点，item 228）。
- **自动测速**：`auto_test_s`（默认 300s，0=关）——服务器后台线程定时测全部节点并更新缓存，节点页「状态」列、自动取路与链式推荐都按这轮的延迟算（测速超时记「超时」，不算可用）；**与网页无关，关掉浏览器照常运行**（概览页可看上次结果）。节点列表里「未测」=本轮还没测过，「超时」=测了但没通过。自动测速后的地理分析若被 45s 预算/上限截断或仍缺实测 IP/geo，会自动对刚测出的有延迟节点做有界跟随补齐（最多再 2 次/总 3 遍，不重测延迟；真实探测失败/仍截断如实保留 partial/fail），不用人工再点一次「测速全部」。
- **「上次测速」那张卡读哪个数**：`GET /api/v1/status` 的 `last_auto_test` 有三个数，别混——
  `usable`（**可用**：未停用且 `delay_ms <= max_ms`）、`measured`（本轮**测出数值**的节点数，测速超时记 `"x"`、不计入）、`total`（节点总数）。
  面板写的是 `上次 HH:MM:SS · <usable>/<total> 可用（<measured> 个测出数值）`。`ok` 是 `measured` 的老名字，只留兼容，**不能当可用数读**：
  2026-12-12 的线上快照是 `total=301、measured=64、usable=2`，把两者当同一个数会把可用数放大 32 倍。
- **`last_auto_test` 永远是上一次成功的那轮**（`auto_health` 里是失败那条路）：失败不再覆盖它，否则「上次成功是什么时候、那时测出多少个数」会被一句 error 抹掉，
  而页面上每一处「按 N 分钟前那次测速」用的正是那批数。`status.auto_health` 给 `failures` / `last_fail` / `last_fail_age_s` / `retry_in_s`（连续失败几次、为什么、多久再试）
  与 `last_ok_ts` / `last_ok_age_s`（上一次成功在哪一刻）；`retry_in_s` 只在**正在失败**时给，成功那轮排的是下一次定时测速、不是重试；
  给不出时点/退避时一律 `null`，绝不写 0（0 读起来是「刚刚」「马上重试」）。设置里关掉自动测速时 `enabled: false`，面板写「已关闭」而不是拿旧的失败记录报警。
- **概览「门限内可用（缓存）」那张卡读哪个数**：`GET /api/v1/status` 另有三个缓存口径的字段，同样别混——
  `cache_usable`（缓存里**未停用且 `delay_ms <= max_ms`** 的节点数）、`cache_measured`（缓存里**拿到延迟数值**的节点数，超时记 `"x"`、不计入）、
  `cache_fresh`（缓存里**有测速记录**的节点数，含超时那批）。
  **三个数都只数当前节点名单里的名字**（与自动测速同一个口径）：缓存可能是换订阅之前那一轮写下的，
  里面留着已经不存在的节点名，以前按缓存键统计会出现「可用数 > 节点总数」，面板直接写 `4/2 可用`。
  那些对不上名单的记录不丢也不混进来，单独报 `cache_stale`（缓存里有、但已不在节点名单里的记录数）。
  面板写的是正文 `2/301 可用` + 副行 `缓存 · 40 分钟前测的 · 64 个有测速记录`（分母 = 节点总数 `node_count`，与「上次测速」卡一致；
  限定词「缓存」放副行是因为 390 窄屏主行放不下，卡片标题与 `title` 已经写明是缓存口径），
  `title` 写明「来自缓存的测速结果，可能已过期；点『立即测速』刷新」。
  同一份线上快照是 `cache_fresh=301、cache_measured=64、cache_usable=2`——拿 `cache_fresh` 当可用数会放大 150 倍，
  两张卡就会自己打脸（一张写 `2/301 可用`，另一张写 `301`）。
- **这批延迟是什么时候测的**：`cache_ts`（epoch 秒）/ `cache_age_s`（多少秒前）/ `cache_stale`。
  面板的「缓存」卡、「分区表」与「设置页分区阈值提示」、「链式推荐」的提示都会写出来（`40 分钟前测的`）。
  *数据来源*：可见延迟是 `last_delays` 打底 + 本轮内存缓存覆盖同名（item 228）；内存缓存非空时用其中最新一条的测量时刻（`cache.newest_ts()`，scoped 补测后就是刚测那一刻），缓存为空时退回 `runtime/last_delays.json`，时间取**该文件的 mtime**（对这个文件来说就是上一次把整轮测速写下来的那一刻）。
  **给不出时间时两个字段都是 `null`，不许拿 `0`（=「刚测的」）冒充**：不知道就说不知道。
  为什么必须带时间：`2/301 可用` 本身不带时间，而这个数可能是上一个进程写下的（**每次上线都会重启**，
  重启后到首轮测速之间那几分钟正是这样）、也可能是几天前的——两种都跟「刚才没测」长得一样。
- **按国家分区的成员数、链式推荐的中转，也是按那批延迟算的**：`GET /api/v1/zones`、
  `POST /api/v1/zones/preview`、`GET /api/v1/chains/suggest` 三个回执都带 `delays_ts` / `delays_age_s`
  （同样不知道时是 `null`），面板在这三处都写「按 N 分钟前的测速算的」。
- **面板 Token**：只用于打开面板/API 鉴权，输入一次自动存浏览器 localStorage（输入框掩码显示），刷新/重开不用再输。

## 节点出口 IP / 地理位置 / 经纬度（item 206）

**只要节点这一轮测出整数延迟**（`last_delays` 为整数），就会探测它的真实出口 IP 并查地理位置（国家、城市、经纬度），写进 `runtime/ipq.json` 的 `nodes` / `ips` / `node_ip` 三键与 `/api/v1/nodes` 响应（每行顶层 `ip/country/city/lat/lon/ip_ts/info_ts` 与 `geo/geo_source`），重启后保留：

- **与纯度开关解耦**：这条路径始终运行，`ipq_enabled` **只**控制下面四源纯度评分。生产 `ipq_enabled=0` 时仍会探测出口 IP 与地理位置（只查 ip-api 批量，不调用另外三个纯度源、不算/不改纯度分），旧的纯度记录同 IP 时原样保留（其纯度新鲜度 `info_ts` 不被地理刷新改成现在，`_qscore` 仍按原情报时刻判过期）；纯度关闭时 `ipq_health` 的顶层纯度账本（`last_ok_ts` / `failures` / `last_run` 等）也不动，只写 `geo` 子视图。
- **自动触发，不靠人工点**：自动/手动测速（`refresh_delays()`）结束后都会跑；启动/重载后若盘上已有延迟记录，自动测速后台线程下一拍先跑一次地理分析（`auto_test_s=0` 也覆盖）。后台自动测速首轮地理分析若有延迟节点因预算/上限没轮到或仍缺实测 IP/geo，会按同一语义（`check_ip_quality(scope=刚测出的有延迟节点)`，与前端 `analyze_only` 相同，不重测延迟）做有界跟随补齐：最多再 2 次（总 3 遍），补齐到 `geo.last_status=ok`、无截断、无缺节点，或一轮无进展即停；真实探测失败/仍被截断如实保留 `partial`/`fail` 与原因，不伪造 ok；`ipq_enabled=0` 时仍不动纯度账本与旧 `info_ts`。无延迟/已删节点不分析；已删节点的旧记录会清理，不发外部请求。
- **按 IP 缓存/复用**：节点→出口 IP 缓存 6h（`NODE_IP_TTL`），IP 情报缓存 48h（`IPQ_TTL`，地理专用查询记 `geo_ts`，旧记录无该字段回退 `ts`）；同一出口 IP 的多个节点共用一份情报并合在一次 ip-api 批量请求里，缓存期内不重复外呼。复用的旧 IP/旧情报不把 `ip_ts`/`info_ts` 写成刚刚；`ts` 仍是这一轮刷新时刻。
- **多端点回退 + 慢节点超时**：出口 IP 探测固定按 `EXIT_IP_ENDPOINTS` 逐个尝试（`http://api.ipify.org`、`https://api.ipify.org`、`http://ifconfig.me/ip`、`https://ipinfo.io/ip`、`http://icanhazip.com`，HTTP/HTTPS 混合，不从外部输入拼接）；单端点抛错/超时/HTTP 错误/空回执/非 IP（HTML 等）就换下一个，回执必须过 `looks_like_ip()`。单次尝试超时不低于 8s，按已知节点延迟 3× 放宽、封顶 15s（`EXIT_IP_MIN_TIMEOUT_S` / `EXIT_IP_MAX_TIMEOUT_S` / `EXIT_IP_DELAY_FACTOR`），所以 1199/1219ms 这类 `availability=timeout` 的慢节点仍会被探测，不因超过 `max_ms` 被排除。
- **每节点上限与预算公平**：每节点总尝试上限 `IPQ_NODE_ATTEMPT_BUDGET_S=16.5s`（保证两次最短 8s 尝试），同时受全局 `IPQ_BUDGET_S=45s` 截止时刻约束；剩余预算不足 8s 时不再启动新节点。慢/失败节点不能无限重试挤光全局预算，其余节点仍能拿到剩余预算；未启动探测的节点记 `skipped_budget`，探过但没探到 IP 的节点记进 `geo.node_failures`，二者分开不混淆。失败节点不写成功缓存，下一轮自动重试。
- **失败不编造、逐节点原因可见**：出口 IP 探测失败/超时、ip-api 失败或返回空、预算（`IPQ_BUDGET_S`）或上限（`IPQ_MAX_IPS`）截断时，不写 0/0、不拿地区质心冒充实测；同 IP 同节点旧情报原样保留（旧时刻不变），不写假 IP/坐标。`status.ipq_health` / `/api/v1/nodes` 的 `geo.node_failures`（进程态只读映射，不改 `ipq.json` 三键）给出 `{节点: {ts, age_s, reason, tried:[{endpoint, error}]}}`：每节点尝试过哪些端点、最后错误类别（超时 / HTTP xxx / 连不上 / 回执不是 IP / 空）；轮级 `last_fail.reason` / `last_run.reason` 分开写「这一轮没有探到 N 个节点的出口 IP」与「另有 M 个节点因时间预算这一轮没轮到」。节点页对仍未定位的延迟节点显示「未定位」并在 `title` 带逐节点原因（无逐节点原因时回退地理健康原因），不把 `region:*` 估算坐标显示成实测；延迟格有数值时（含 1199/1219ms 且状态超时）写「超过门限」而非「测速超时、没有数据」。
- **旧 `ipq.json` 兼容**：三键结构不变，旧记录无 `geo_ts` 照常读；只有国家/城市、`lat/lon` 为 null 的旧情报不算地理缓存命中，下一轮会补查经纬度。

## IP 纯度评分

在探测出口 IP / 地理位置的同时，`ipq_enabled=1`（默认开）时再四源交叉打 0–100 纯度分（结果缓存 48h；关闭只停止本节的评分，不影响上面的地理分析）：

| 源 | 判定 |
|---|---|
| ip-api（批量） | 机房 -35 / 代理 -25 / 移动 +5 |
| ipapi.is | 100-risk_score，机房/VPN/代理/Tor/滥用再 -15（风险分需 `ipq_ipapi_key`） |
| proxycheck.io | 100-risk，type 为 VPN/SOCKS/Proxy/Hosting 再 -15 |
| StopForumSpam | 滥用出现次数 ×25 扣分 |
| **ASN/ISP 关键词** | ISP/ORG/ASN 文本命中托管/VPN 关键词（hosting/vps/vpn/cloud/机房/云…）-15 |

纯度 = 拿到的那几路 part 的均值；**探测经内部 HUB-PROBE 组 + 共享探测口逐节点进行，节点不需要独享端口**——所有测速可达的节点（不只端口条目里的）都有纯度分；出口 IP 映射缓存 6h，之后才重新探测。列表默认按「可用 → 纯度降序 → 延迟升序」排，同出口 IP 合并成一行并标「别名 N」；标签由探测结果推出来（家宽/机房互斥，另有移动/代理/Tor），接口仍返回 `tags`（节点页已不显示标签列）。纯度关闭时 `node_quality`/`quality` 仍带出口 IP 与地理字段，纯度字段为 `score:null,score_parts:0,sources:[]`。

**一个源的 100 不是全量判据。** 均值只除**拿到的那几路**，所以 1 个源答上来时也能算出 100——以前它与 4 个源的 100 在面板上长得一模一样。现在每条 `node_quality` 记录带 `score_parts`（算分用了几个 part）与 `sources`（哪几个源：`ip-api` / `ipapi.is` / `proxycheck` / `stopforumspam`），
`GET /api/v1/nodes` 的行里分别以 `score_parts` / `quality_sources` 给出去；节点页已移除纯度列（item 210），纯度分仍在接口与选路/排序里使用。
**分数算法没有改**（`ipq_score()` 一字未动）：这只是把原本就分开算的 1–4 个 part 标上来源。

### 这条路失败时会说（`ipq_health`）

`check_ip_quality()` 跑在测速那一轮里（`refresh_delays()` 调用），**四个源分开记**：每个源回答了几个 IP、挂了的原因（`超时` / `HTTP 503` / `回执不是 JSON` / `连不上（…）`）。
**批量源（ip-api）挂了不再把整轮带走**：继续用 `ips_cache` 里 48 小时内的旧情报算分；这一轮探到的出口 IP 照样写盘（`node_ip` 与 `ipq.json`）。连兜底都出错时也只记一次失败、留一行，不再让调用方只剩 `service.log` 里一行 traceback。

`GET /api/v1/status` 的 `status.ipq_health`（`/api/v1/nodes` 也带同一份）：

| 字段 | 说明 |
|---|---|
| `enabled` | 设置里的 `ipq_enabled`（**只表示纯度开关**）；`false` = 四源纯度评分关掉了，不是「没有数据」 |
| `geo_enabled` | 出口 IP / 地理分析始终开启（`true`）；与 `enabled` 解耦 |
| `geo` | 地理子视图：`{enabled,last_run_ts,last_run_age_s,last_ok_ts,last_ok_age_s,failures,last_fail{ts,age_s,reason,source},last_status,last_run,last_skip,skipped_budget,skipped_cap,has_data,records,node_failures{节点:{ts,age_s,reason,tried[{endpoint,error}]}},ttl_s,ip_ttl_s}`；`last_status` 取 `ok/partial/fail/skip/none` |
| `ip_ttl_s` | 节点→出口 IP 复用窗口（`NODE_IP_TTL=6h`） |
| `last_run_ts` / `last_run_age_s` | 最近一次**纯度真跑**的时刻 / 多久前；没跑过是 `null`（纯度关闭时只更新 `geo` 子视图，顶层纯度账本不动） |
| `last_ok_ts` / `last_ok_age_s` | 最近一次**四个源全绿**的时刻 / 多久前；没全绿过是 `null` |
| `failures` | 连续没全绿的轮数（partial 与 fail 都算；全绿一轮清零）；纯度关闭时不变 |
| `last_fail{ts, age_s, reason, source}` | 最近一次失败：什么时候、为什么、哪个源 |
| `skipped_budget` / `skipped_cap` | 最近一轮被时间预算（`IPQ_BUDGET_S`）截掉的节点数 / 被数量上限（`IPQ_MAX_IPS`）截掉的 IP 数 |
| `sources` | 四个源各自 `{ok, asked, answered, failed, reason}`；`asked=0` 的源是**没问过**，`ok` 为 `null`（不知道，不是成功） |
| `last_run` | 这一轮的计数：`checked` / `updated` / `probed` / `new` / `ips_saved` / `quality_updated` / `status` / `reason` |
| `last_status` | `ok`（全绿）/ `partial`（有源失败但纯度更新了）/ `fail`（纯度没更新）/ `skip`（没有可测节点）/ `none`（还没跑） |
| `has_data` / `quality_records` | 有没有纯度记录 / 几条；重启后 `last_run_ts` 是 `null` 而记录还在，面板据此说「不知道是哪次刷的」 |
| `auto_test_s` | 重试方式：`0` 时面板明说「只有手动测速才会重试」，不假装有定时器 |

**时点给不出就是 `null`，绝不写 `0`**（0 读起来是「刚刚」）。每次运行在 `runtime/service.log` 留**一行**（成功 / 部分成功 / 失败 + 各源计数 + 预算与上限截掉多少），不再把 traceback 折进日志行。
面板：概览的「出口 IP / 纯度」块与节点页 `#nodes-ipq` 那行说四种话——全绿 / 部分源（这一轮只有 N/4 个源答上来）/ 失败（含「出口 IP 已写盘、纯度没更新」）/ 关掉（不是没有数据）。新服务端带 `geo_enabled` 时：纯度关掉只关四源评分，面板明说出口 IP / 地理位置仍会更新，并按 `geo` 子视图报告最近一次地理刷新/失败原因/预算上限截断；节点页空着的出口 IP / 地理位置单元格 `title` 改读地理健康（有 `geo.node_failures` 时优先用该节点的逐节点原因），不再把纯度关掉画成「没有出口 IP」。延迟节点仍未定位时位置列可见写「未定位」+ `title` 原因，不拿地区估算质心冒充实测。
老服务端没有 `geo_enabled` 字段时维持旧话术（关闭态写「已关闭」与恢复路径：设置 → IP 质量检测 → 开启）；开着但这一轮没跑过（`last_run=null` 且 `sources.*.asked=0`）才写「还没跑」。
一条出口 IP 都没有时，节点页「按出口 IP 合并」开关旁会写「现在没有出口 IP，按出口合并不会生效」，并附地理健康的原因（失败原因/还没跑/截断）——不然开关前后都是 23 行，看起来像开关失效。
还有一种是「这个进程还没跑过一轮、但盘上有旧记录」：以前只写「这个进程启动前刷的」，而「启动」没有落点；现在用 `status.process` 分四种形态说，且都不编时间：起点可用 → 「早于 14:32 这次启动（3 小时前）刷的」；**空回执 `{}`（`STATUS` 初值 = 面板还没取到过 `/status`，这是面板自己的缺失，不是服务端的毛病）**→ 「面板还没取到状态回执，所以不知道这次进程是哪一刻起的（刷新后再看）」；`started_ts` 为 `null` → 「服务端不知道这次进程是哪一刻起的」；回执有别的键但没有 `process` 字段（老服务端）→ 「这个服务端没给进程起点」。判据是「这份回执是不是空的 / 有没有取到过」，不能只判 `st == null`——真界面传的是 `STATUS` 的初值 `{}`。节点页这条路由 `loadNodes()` 渲染，`/api/v1/nodes` 回执不带 `process`，所以显式把最近一次 `/status` 的 `STATUS` 传进 `ipqHealthText()`（`Pool` 构造只发生一次，起点不会变）。

**这些数各自是什么时候量的**（两套缓存各有窗口：出口 IP 6h、IP 情报 48h）——复用是省外部请求的设计，
但复用来的和刚探的在格子里长得一样，而这一页正是拿来挑节点、勾进端口条目、判断「这条链出口落在哪」的。
所以节点页头部（`#nodes-age`）写「延迟按 N 分钟前那次测速 · 出口 IP 最旧 X 前测得 · 位置情报最旧 X 前查的」，
每行的出口 IP / 地理（含经纬度） `title` 写这一行自己的时点；`GET /api/v1/nodes` 的回执里
`delays_ts`/`delays_age_s` 是**表里这批延迟**的时刻（与列表同源：可见延迟合并结果；缓存非空取本轮最新测量时刻，缓存空退回 `last_delays_ts`，不是另算一份），
行里的 `ip_age_s`/`quality_age_s` 是那条出口 IP / 那份情报的年龄，`ip_ttl_s`/`ipq_ttl_s` 是两套窗口本身。
**给不出时点就是 `null`，面板说「不知道是哪次测的」，绝不写 `0`（=「刚测的」）。**
同一份回执还带 `ipq_health`（下面「这条路失败时会说」），节点页 `#nodes-ipq` 那行与行里的
`score_parts` / `quality_sources` 都出自它：这一栏是哪一刻刷的、后来失败了几次、每个源答了几个，
与单元格里的数同一时刻、同一批源，面板不自己再数一遍。
一条记录内部保留三个时刻：`ts`（这一轮什么时候刷的）、`ip_ts`（这个节点的出口 IP 什么时候测的）、
`info_ts`（这条 IP 的情报什么时候查的）——纯度分的新鲜度按 `info_ts` 判（超过 48h 退回中性 60），
因为「这一轮刷新过」不代表「这份分数是新的」：重探失败时记录会沿用旧情报。
`/api/v1/nodes` 每行顶层也带 `lat/lon/ip_ts/info_ts`（缺为 `null`），`quality` 保留同一份记录；`ipq.json` 的
`ips[ip]` 在纯地理查询时用 `geo_ts` 记时刻，不刷新旧纯度情报的 `ts`。

## 与 Hub / CPA 对接

- Hub（8788）的「自动发现 mihomo 端口」可以扫本机的端口条目（例如 `127.0.0.1:20000-20099`）；本机部署时给 hub 加 `WB_PROXY_DISCOVER_HOST=127.0.0.1`（重启 hub 生效），配合出口延迟门禁（握手 ≤300ms 可勾选）与「每槽账号数」自动分配。
- CPA 或任意程序：用你在「端口」页建的端口；random/chain 直接连，sticky/specify 用面板「连接」里复制的 `账号:密码`。也可以用 pick API 按账号动态取端口与凭据。

## 把本服务器当节点用

面板的「本地节点」页面已移除（item 208）；后端 `GET /api/v1/local` 与 `/local-node.yaml`、`/local-merged.yaml` 公开下载、`runtime/local.json` 身份数据保留，仍提供 yaml 下载、订阅地址与 vmess 链接，最多**两个节点**：

| 节点 | 链路 | 什么算「能生成」 |
|---|---|---|
| `<名>-CF(推荐)` | CF 域名 443 → sing-box(`MPOOL_CFWS_PORT`，默认 8443) | 学到了 CF 域名 **且** 那个口上真有人在听 |
| `<名>-直连IP` | 公网 IP:`MPOOL_LOCAL_VLESS_PORT`（默认 17990） | 探到了公网 IP **且** 那个口上真有人在听 |

**没有人在听就不给地址**（`GET /api/v1/local` 的 `nodes[].available=false` + `reason`，`vmess_urls` 里没有这一条；两个都没有时 `/local-node.yaml` 回 409、不生成文件）。原因按种类分开说，别合成一句「异常」：

- CF：域名还没学习到（用 IP 访问学不到） / 没装 sing-box（**镜像里就没有**，见 `.dockerignore`） / sing-box 没在运行 / 进程在但口连不上；
- 直连：还没探到本机公网 IP（`MPOOL_PUBLIC_IP` 可写死） / mihomo 内核没在应答。

判据是去 `127.0.0.1:<port>` 做一次 TCP 连接（`Pool.port_listening`）——「进程对象在」不等于「口上有人应答」，这一条在端口条目上已经吃过十几次亏，这里补上。合并订阅（`/local-merged.yaml`）在本机节点给不出地址时**保留你机场的节点**，并在文件头写清少了哪个、为什么。

CF 域名自学习：开一次面板即自动记录。共享出口退场后，原先桥接 7890/7891/7892 的 `-CF-固定 / -CF-轮换 / -CF-分配` 三个节点一并删除（它们没有终点了）。

注意：平台 CF 域名是 HTTP 层终结，HTTP 代理 CONNECT / SOCKS5 直穿不过去，所以远程用本机出口要走上述 vmess+ws 节点；要用池子的端口条目，直接连对应端口（需平台放行）。

## 面板不会自动刷新：顶栏那行写着数据是几时取的

面板**没有定时轮询**——`/api/v1/portentries` 会逐个端口做一次 SOCKS5 握手（整次 2 秒预算）、
`/api/v1/status` 每次都要探一次内核控制口，拿它们当轮询等于让面板自己不停敲内核。所以数据只在
「进面板」与「每次动作之后」取一次，顶栏那行则常驻写明：

| 那行写什么 | 含义 |
|---|---|
| `数据取于 14:32（30 分钟前）` | 整页的数都是那一刻取的；年龄随时间自己变长（10 秒重画一次文字，不发请求） |
| `这次没取到数据（上次成功 14:02，30 分钟前）：<原因>` | 页面上的数还是上次成功取到的那一份——**不是现况** |
| `还没有取到数据` | 进面板以来一次都没取到 |

点那行即重新取一次（等价于刷新当前页）。取不到数时左上角的绿点会变成**空心**且不亮：绿点是
「此刻内核在应答」的结论，没取到就是不知道，不沿用上一次的颜色。Token 失效（服务端换了
`MPOOL_TOKEN`）会直接回登录层并写明原因，而不是停在旧数据上弹一句「HTTP 401」。

## 面板样式（单色近黑工作台）

面板是**编辑器级暗色/亮色**那一族（Linear / Vercel / Raycast），不是 Material Dark、深蓝、纸感暖色或霓虹。
样式表、字体与自查脚本都在 `static/` 与 `tools/`：

| 文件 | 作用 |
|---|---|
| `static/app.css` | 唯一颜色来源：`:root`（亮）/ `[data-scheme="dark"]`（暗）/ `@media`（跟随系统）三块令牌，组件只写 `var(--*)` |
| `static/fonts/inter-latin.woff2` | Inter 自托管，仅 latin 子集（48KB）；中文不引字体文件，走 PingFang SC → HarmonyOS Sans SC → Noto Sans CJK SC → Source Han Sans SC |
| `static/fonts/jetbrains-mono-latin.woff2` | JetBrains Mono latin 子集（40KB），等宽场景用 |
| `tools/ui-audit.mjs` | 交付前自查：圆角/字号白名单、令牌三块一致性、禁用色、卡片不投影、单色图表、暗色勾选可辨 |
| `tools/contrast-check.mjs` | 对比度实测（WCAG 公式，逐 token 解析），状态 chip 在普通行与选中行两种底上各量一次 |
| `tools/listeners-watch.py` | 上线核对 / 监控：问「每个端口上现在是谁在应答」，一次核对或一直看着（只用标准库，退出码是契约） |
| `tools/panel-nodes-smoke.mjs` | 节点页渲染冒烟：最小 DOM 跑 `index.html` 的脚本，验精简列头、合并行、经纬度、来源页同源计数与失败/空/缺字段边界 |
| `tools/panel-zones-smoke.mjs` | 端口页渲染冒烟：手写条目表 / 国家分区表 / 绑定解析与保存 |
| `tools/panel-freshness-smoke.mjs` | 整页时刻冒烟：取到 / 这次没取到 / 从没取到 / Token 失效 四条路，以及「定时器只重画那行字」 |
| `tools/panel-auth-smoke.mjs` | 鉴权链路冒烟：最小 DOM 跑面板脚本，验 no-token / 示例 token / 真 token / 需鉴权四条路 |
| `tools/panel-members-smoke.mjs` | 端口条目成员多选冒烟：最小 DOM 验鼠标点选/取消计数与保存集合、via 保留、筛选回车只增不减 |

```bash
node tools/ui-audit.mjs        # 检查项数以当次输出为准，退出码 1 = 有 FAIL
node tools/contrast-check.mjs  # 对比度组数以当次输出为准，要求全部 ≥ 4.5:1
.venv/bin/python tests/run_all.py
```

前两条命令（`ui-audit` / `contrast-check`）与面板渲染冒烟都在 `run_all.py` 里（`TestDesignGuards` 跑
ui-audit 与 contrast，`TestPanelSmokeScripts` 跑五个面板冒烟）：手动跑到不了每一轮，红着也能合进去。
`run_all.py` 还把 **SKIP 当失败**——没有 node、没有 `bin/mihomo`、不是完整 git 检出时，
相关用例会 skip，而 `unittest` 默认把 skip 算通过；门禁现在会把它们逐条列出来并退出 1。
确知是环境限制（源码包、临时容器）时用 `MPOOL_ALLOW_SKIP=1` 显式豁免，它会在输出里
写明「这一轮这些用例没有验」。

会**真占口**、或会**真查宿主占用**（`save_port_entry` 新建 / 停用→启用那条路）的端口，
用例里都不再写死：`_FakePeer` / `_occupied` / `_socks_listener` / `_our_listener` /
`_answering` 与内联 holder 都改由 `tests/portpool.py` 在 20200-20998 里选口：认领段由
`runtime/.portpool-claims/` 的段锁协调，段内从本 checkout 路径哈希派生的偏移起扫；
每个候选都真 bind+listen 一次，撞了（`EADDRINUSE`）就换下一个，失败会报出试过的口；
分区用例注入的那个窗口也先整段验空（`free_block`）。纯生成 / pick 图层的字面量口
（`_entry(20001)`、`TestPortOccupancy` / `TestCoreSupervision` 里的 `20006`-`20010`
之类）只是数据：不 bind、也不查宿主占用，不算依赖。

**同一棵 checkout** 上可以同时跑两套 `tests/run_all.py`：段锁就在这棵 checkout 的
`runtime/.portpool-claims/` 里，两个进程各认领一段，这是确定的（不看 pid、不看运气）。
**两棵不同 checkout**（两个 worker 各自的 worktree、核 PR 时另拉的 clone）之间没有共享
可写状态，锁放不进去，那一半只能靠「起始段 + 段内起点都从 checkout 绝对路径哈希派生」
把两个进程错开——是**错开不是锁**：约 1/900 会派到同一段同一偏移，宿主上不属于门禁的
进程、以及 `free_port()` 探空到真用之间的窗口仍是概率性的残余风险。所以别把上句读成
「任何两套门禁并发都安全」；确定 / 概率这条边界与逐条残余风险见
[docs/plan/portpool-cross-checkout.md](docs/plan/portpool-cross-checkout.md)。

**中间文件也不许共享固定名**：判据是「唯一性的范围 = 共享同一个 /tmp 的进程集合」，
不是「同一个进程/同一个用例」——端口（`tests/portpool.py`）、容器名
（`SMOKE_NAME=smoke-gate-<pid>`）、用例临时文件名都按这条走，`deploy/docker-smoke.sh`
那四个响应体也一样（写进这次运行自己的 `mktemp -d` 目录，跑完连目录一起删；
`SMOKE_TMP` 可指定父目录）。固定名回潮的代价是并发的那套门禁互相截断，红在错的一步。
还剩哪些只能靠重跑
（`free_port()` 返回到断言之间口被抢走、分区窗口内被占等）逐条列在
[docs/plan/test-port-isolation.md 的「item 103」一节](docs/plan/test-port-isolation.md#item-103数据口不再依赖-20000-20099-此刻空闲)。
上面那条「SKIP 算失败 / `MPOOL_ALLOW_SKIP=1` 才豁免」的老规矩不变。

约定与禁令（改样式前先看）：

- 圆角只用 8（控件）/ 10（导航项、提示条）/ 14（卡片）/ 999（chip）；字号只用 11/12/13/14/16/20/22/26/30；
  字重只用 400/450/500/560/600/650。
- 卡片零阴影，分层靠 1px 发丝线（暗色 9% 白、亮色 14% 黑）；只有浮层（登录层、Toast）用
  `--shadow-pop`（surface-2 底 + line-strong + 大阴影 + 1px 内高光）。
- 主按钮 = brand 底 + on-brand 字（零彩度黑/白）；行内动作一律次级按钮，一屏不会出现一列主按钮。
- 禁止：彩色主色、渐变、发光、毛玻璃、6px 圆角、emoji 图标、页面自己写颜色（切主题会停在旧色）。
- 主题切换在右上角（auto → light → dark，存 `localStorage.mpool_scheme`）；首帧由 `<head>` 内联脚本定色，不闪。

## 用 systemd 守护（推荐）

> 这一节是本机（开发机 / 演练机）的起法。**生产已经搬到 NAS 的 docker compose**（见下面
> 「生产部署（NAS）：打 tag 才上线」），本机不要再跑生产的一份，否则两边数据各走各的。

`start.sh` 只是 `setsid nohup` 起一个后台进程：面板既没有守护，又**留在当前命令的 cgroup 里**。从终端会话、脚本或 agent 命令里起的实例，那条命令的会话一结束（systemd transient scope，`KillMode=control-group`），面板和内核会被一起收掉，而且不会自己回来——2026-12-11 线上就是这个状态：面板与内核同一个 `dsh-subprocess-*.scope`，机器上既没有 systemd unit 也没有 cron，只能靠人发现、人重启。

交给 systemd 之后至少面板这一层有人管了：退出即拉起（`Restart=always`，5 秒后重试），重启机器、注销登录后也按 `enable` 状态自己起来。内核是面板的子进程，停服务时整组收掉（`KillMode=control-group`），不会留一个还听着 20000+ 端口的孤儿 mihomo。

```bash
./deploy/install-unit.sh                  # 装成 mihomo-pool.service 并 enable --now
systemctl --user status mihomo-pool       # 状态
journalctl --user -u mihomo-pool -f       # 面板日志（内核日志仍在 runtime/mihomo.log）
./deploy/install-unit.sh --print          # 只打印渲染出来的 unit，不安装
```

- 装了之后 `./start.sh` / `./stop.sh` 自动转给 `systemctl --user start|stop`（读项目根目录的 `.systemd-unit`），原来的用法不用改；**停服务必须走 `stop.sh` 或 `systemctl --user stop`**，只 `kill` 面板进程会被 `Restart=always` 立刻拉回来。
- 第二个实例：`./deploy/install-unit.sh --dir /path/to/second --name mihomo-pool-2`，五个端口按下一节改。
- 注销登录后要它继续跑：`sudo loginctl enable-linger $(id -u)`（安装脚本会检查并提示）。
- 卸载：`systemctl --user disable --now mihomo-pool && rm -f ~/.config/systemd/user/mihomo-pool.service .systemd-unit`。

## 用 Docker 部署

镜像里自带面板、mihomo 内核与 geo 库（`geoip.metadb` / `geosite.dat`），一个容器就是一台 pool；
运行态（端口条目、内核日志、secret）在 `runtime/`，来源与端口范围在 `configs/`，两者挂卷留在宿主机上。

```bash
cp .env.example .env && $EDITOR .env   # 至少改 MPOOL_TOKEN，compose 会把它当变量源
docker compose up -d --build           # 首次构建要下内核与 geo 库
docker compose logs -f                 # 面板日志（内核日志仍在 runtime/mihomo.log）
docker compose down                    # 停；runtime/ 与 configs/ 不删
```

不想用 compose，等价的一条命令：

```bash
docker build -t mihomo-pool:local .
docker run -d --name mihomo-pool --restart unless-stopped --network host \
  -e MPOOL_TOKEN=<自己的 token> \
  -v "$PWD/runtime:/app/runtime" -v "$PWD/configs:/app/configs" \
  mihomo-pool:local
# 面板 http://<服务器IP>:8006/
```

- **配置走环境变量**：面板先读根目录 `.env`、再用真实环境变量覆盖，所以 `docker run -e MPOOL_TOKEN=...`
  直接生效，不必往镜像里塞 `.env`（`.dockerignore` 明确排除 `.env`，别把线上 token 打进镜像）。
- **默认 host 网络**：端口条目是运行期动态开的（默认 20000-20999），逐个 publish 上千个端口既没必要
  也会把 iptables 撑坏；host 网络上面板直接听 8006，容器里绑 `127.0.0.1` 的控制器（9095）与探测口
  也仍只在本机可达。macOS/Windows 或不想用 host 网络时，改成 `ports:` 只映射面板端口与你实际用的出口端口段。
- **换内核版本**：`--build-arg MIHOMO_VERSION=v1.19.34`（compose 里改 `args`）。
- **被墙环境构建**：内核与 geo 库在构建期从 GitHub 取，直连会被 reset，用前缀跳过：
  `docker build --build-arg GITHUB_PROXY=https://gh-proxy.com/ .`。
- **下载熬得过上游抖动**：这部分走 `deploy/fetch-asset.sh`——先试 `GITHUB_PROXY` 前缀、再直连，
  每个来源轮流试 3 轮、按 5s/10s/15s 退避，成功才把 `.part` 改名成正式文件。
  为什么要有它：2026-12-13 一次 PR 的 build job 从 GitHub releases 取内核**连续 4 次拿到 504**
  （`curl --retry 3` 的默认退避只有 1/2/4 秒），镜像构建失败；重跑同一条 job 39 秒就绿。
  打 tag 上线时同一次抖动换来的就是「上线失败 + NAS 自动回滚」，所以这一步宁可多等几十秒。
  `FETCH_TRIES` / `FETCH_BACKOFF` 只在调试时用（门禁里靠它们把退避压成 0 秒）。
- geo 库放在镜像的 `/app/geo`、由入口脚本在启动时补进 `runtime/`：`runtime` 一挂卷就会盖掉镜像里的文件，
  那时若订阅带 `GEOSITE` 规则，整份配置会 400（见下面「注意」第一条）。卷里已有同名文件时不覆盖。

镜像发布：**只有打 `v*` tag 才构建并推 Docker Hub**（`<DOCKERHUB_USERNAME>/mihomo-pool:<完整 40 位提交号>`、`:latest`）。
镜像 tag 是**完整 40 位**提交号，不是前 12 位：NAS 的版本漂移监控拿最新 `v*` tag 指向的 40 位提交号
和 `image:` 里的 tag 比，截短就永远对不上——每打一个 tag 都问一张「有新版本，升级？」。面板与回执里
只**显示**前 12 位，那只是显示，真正的 tag 与 `MPOOL_TAG` 都是完整的那一串。
推到 `master` 与 PR 都只构建 + 冒烟、不推镜像：合并 master 是「代码进去了」，打 tag 才是「这一版可以发」。
推送要仓库 secrets `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN`；没配就只构建、日志里告警，不会让
tag 构建失败。tag 推完还会自动上线，见下一节。

镜像到底能不能用，只跑一遍才知道：`deploy/docker-smoke.sh` 把镜像当服务起在 `18076`（不占 8006），
走完「/health 200 → 镜像自报的版本 = tag、来源是 image → geo 补进卷 → 导订阅后内核 core_alive →
端口条目的 listener 在听 → **每个端口条目都由本池在应答** → 容器自检 healthy」，任何一环断都退
非零并 dump 面板日志。倒数第二环跑的就是下面「上线核对」那个脚本（`tools/listeners-watch.py`，
退出码 0 才算过）——冒烟与上线核对用同一把尺，它另放一条已停用的条目，被认成「已停用」而不是故障。
本地验镜像、CI 的 docker workflow 用的都是这一条：

```bash
docker build -t mihomo-pool:local . && ./deploy/docker-smoke.sh mihomo-pool:local
```

上线前想先在自己机器上把「新镜像 + 生产数据**副本**」跑一遍（既有 `runtime/`、`configs/` 撞上新
代码会不会出事，CI 的空卷冒烟验不到这一层），做法和实录见
[docs/plan/deploy-rehearsal.md](docs/plan/deploy-rehearsal.md)。

### 生产部署（NAS）：打 tag 才上线

线上跑在 NAS（`xrznas`，192.168.1.4）的 docker compose 里，**本机不再做生产**。部署件在
[`deploy/nas/`](deploy/nas/)：`docker-compose.yml` 是给 NAS 的那份，`sync.sh` 把它同步到 NAS
（默认只打印 diff，`--apply` 才写），`README.md` 写全了首次部署（建目录、写 `.env`、从旧机搬
`runtime/`+`configs/`、改端口段、挪已有条目的端口）、手动上线与回滚。
尾网入口（`tailscale serve` 8007）与 Homepage「网络与代理」两张卡怎么开、怎么关、怎么回滚，
见同一份 README 的「从尾网访问面板」一节。
条目段 `22000-22999` 只放行尾网与本机（NAS 上的 nftables `pool_guard`）、不是整段对外开放，
怎么核、怎么临时放开、怎么收回，见同一份 README 的「代理口的来源限制」一节。
NAS 的部署目录 `/vol1/1000/docker/mihomo-pool/` 只放 `docker-compose.yaml`、`.env` 与 `runtime/`、
`configs/` 两个持久目录，没有源码；镜像 tag 就是 `.env` 里的 `MPOOL_TAG`。

**打 `v*` tag 才上线，合并 master 只验证**：推 `master`（含合并 PR）只构建 + 冒烟，不推镜像、
不发事件；打 `v*` tag（或手动跑 workflow 勾 `publish`）才推 `xirizhi/mihomo-pool:<完整 40 位提交号>` 并让 CI
发一条 `mihomopool.deploy` 事件（`detail.sha` 就是这串完整提交号），NAS 把 `MPOOL_TAG` 改成它重启容器。CI 只在 NAS 回
「上线了…」或「没事可做…」时算成功，回「没上线：…」就红。PR 不推镜像、不上线；没配
`AUTOLOOP_HOOK_URL` / `AUTOLOOP_SOURCE_KEY` 时只告警跳过。

回滚 = 把 NAS 上 `.env` 的 `MPOOL_TAG` 改回上一版（上一个完整 40 位提交号）再 `docker compose up -d`，
数据（`runtime/`、`configs/`）不动；命令在 [`deploy/nas/README.md`](deploy/nas/README.md)。
注意回滚是临时的：下一个 tag 上线又会把最新版推上去。

#### 上线核对：一个口一个口问「现在是谁在应答」

「CI 绿了、容器 `(healthy)`」只证明**进程起来了**：一条 listener 的端口被宿主上别的服务占着时，
内核照样回 204、只在 `runtime/mihomo.log` 里留一行 `listen err`，面板和健康检查都不会红。所以上线
之后（以及任何时候想确认）跑这条，它问的是 `GET /api/v1/listeners`（服务端现问现答，不做缓存）：

```bash
tools/listeners-watch.py --base-url http://192.168.1.4:8006 \
    --token "$MPOOL_TOKEN" --expect-commit <刚上线的 40 位提交号>
```

它答两件事：**线上跑的是不是这一版**（读 `status.panel_version`，镜像自报的 12 位提交号）、
**每个口是不是都由本池在应答**。退出码就是判据，不用解析人话：`0` 全绿 · `1` 有端口是别人的服务 /
没人听，或有条目压根没生成 · `2` 有口没问清（unknown 或预算没轮到，**不是健康**）· `3` 问不到
（连不上 / 鉴权失败 / 这一版还没有这条路由）· `4` 内核不在（这一轮一条口都没探）· `5` 版本对不上
（或线上根本没自报版本）。只用标准库，`python3 tools/listeners-watch.py` 就能跑。

加 `--interval 60` 就变成「一直看着」：只在状态变化时打一行，写进日志就是一条可回溯的记录。
它有一条纪律——**只说自己看到的东西**：不会写「这个口从 03:14 起就坏了」，只会写「本次观察里，
第一次看到它是别人的服务是 03:14」；没在跑的那段时间发生了什么它不知道，也不猜。

「条目还在、只是这一轮没生成 listener」（via 挂了、落点挂了、超出端口段、成员没了…）在服务端
是 `skipped`，不是 `listeners` 里的一行。这个脚本把它们摆回同一张表，说的话是「条目还在，但这一轮
没生成 listener（`via_dead`：…）」——**那不是「条目没了」**。这两件事以前在长期监控里被合并成一句
「不再是端口条目了」，会让人去删一个其实还在的条目，而真正的原因（via 死了）一个字都没有。
只有条目真的被删/停用时才会说「条目没了」。

另一个容易踩的地方是**服务器要扫满预算才回话**（`GET /api/v1/listeners` 现问现答）：所以问端口那条
请求的网络超时至少是 `--budget` 加 3 秒，`--timeout` 给得更小也按这个算。否则 `--budget 10` 配默认
10 秒超时，会在服务器正扫的时候被自己掐断，打印「问不到：连不上 … timed out」——端口全好的机器被
报成一个假故障。内核真的不应答时照样超时，只是不会比预算更早。

## 同一台机器跑第二个实例

`deploy.sh` 是按「一台机器一个 pool」写的：控制器与本地节点端口都是固定的。要在同一台机器
再起一个（演练、试订阅、对比版本），`.env` 里这五处必须都改，否则第二个实例起不来：

| 变量 | 默认 | 说明 |
|---|---|---|
| `MPOOL_PORT` | 8006 | 面板端口 |
| `MPOOL_CONTROLLER` | 127.0.0.1:9095 | mihomo 控制器 |
| `MPOOL_LOCAL_PORT` | 7893 | 本地直连 mixed |
| `MPOOL_LOCAL_VLESS_PORT` | 17990 | 本地 vmess |
| `MPOOL_CFWS_PORT` | 8443 | CF-WS 桥接（装了 sing-box 时） |
| `MPOOL_IPQ_PORT` | 7894 | 纯度探测口（仅 127.0.0.1） |

（端口条目的范围不用改：两个实例各建自己的条目就行，但**不要给两个实例分配同一个端口**。）

## 注意

- 首次导入含 `GEOIP` 规则的机场配置时，mihomo 会自动下载 geoip 数据库（走 GitHub），第一次重载会慢几秒。**离线/被墙环境**会报 `can't download MMDB` 并让整份配置加载失败，此时把 `geoip.metadb`（8.4MB）与 `geosite.dat`（4.4MB）预先放到 `runtime/` 即可，mihomo 会优先读本地文件。
- 运行时配置 `runtime/config.yaml` 是生成的，别手改；`configs/source.yaml` 也是合并产物，改来源请用面板或 `configs/sources/` 下的单文件。
- **端口占用要面板自己查，别信内核**：开端口前面板在本进程里对 `0.0.0.0:port`（和 `[::]:port` best-effort，没有 IPv6 就跳过）各做一次 `bind`，成功立刻 close；不用 `ss` / `/proc`（镜像里不一定有，而且要跨环境可用）。为什么必须自己查——mihomo v1.19.33 实测（2026-12-13）：`0.0.0.0:20998` 已被普通 socket 占着时，`PUT /configs?force=true` **照样回 204**，只在 `runtime/mihomo.log` 里打一行 `level=error msg="Listener PORT-20998 listen err: listen tcp 0.0.0.0:20998: bind: address already in use"`，面板会以为条目开通了并 `os.replace` 落盘。同类事故：NAS 上 21063 被 Home Assistant 占着、而端口段是整段 21000-21999，首次上线被部署预检拦下。检查只发生在**新建条目**、**停用→启用**（`portentries/toggle` 启用，或对已停用条目 `save` 时带 `enabled: true`）
和**分区分配候选口**时，按候选口查，不做全范围扫描（那会把「保存一条」变成 1000 个口的探测，而且 reload 是热路径）。
停用过的条目要单独查一次：停用期间那条 listener 不在内核里、端口是空着的，宿主上别的进程可以在这段时间把它占走；
已经是启用态的条目不用查——那个口正是自己的 mihomo 在听，查了必然误报成「被外人占用」。
- **「测通」也要先问这个口上是谁应答**：`POST /api/v1/portentries/probe` 打之前先做同一句 SOCKS5 问候（`listener_answer`），`foreign` / `none` 直接按「这条端口不存在」回并带上原因，不再往别人的服务上发 `CONNECT`——否则对方的 `400` 会被记成这条链的失败依据（`chain` 条目第三态说的也是「端口上是谁在应答」，不是 `URLError`）。判不了（`unknown`）时照旧真打，不误伤一次正常测通。这和「新建前查」「停用→启用查」「列表里问谁在应答」是同一族的三道门，缺一条就会留下一句误导人的话。
- **上线后只读 postcheck 的端口条目 probe 基线**：`GET /api/v1/portentries` 的 `probe` 是进程内缓存（重启清空，未从面板点「测通」时合法返回 `{}`），NAS 自动上线只探一条启用条目（22001）；默认基线 `tools/prod_postcheck_baseline.json` 只对 22001 要求 `probe_ok:true`，22002/22003 在点「测通」前 `probe={}` 合法（其可达性由 `listeners/listener_state` 与 `tools/listeners-watch.py` 覆盖）；实际 `probe.ok=false`、基线要求 `probe_ok` 却缺失或 `probe.ok` 非布尔仍判 FAIL。
- 日志：内核 `runtime/mihomo.log`，**有上限**（8 MiB，超了由面板自己 copytruncate 成 `mihomo.log.1`，见上面「内核日志」一节；多大、轮转过没有看 `GET /api/v1/status` 的 `logs`）；面板日志看起法——用 systemd 托管时在 `journalctl --user -u mihomo-pool`，用 `./start.sh` 直接起时才写 `runtime/service.log`（那是 `nohup` 的重定向，换成 unit 之后就不写了，面板也不轮转它）。
- 测试：`.venv/bin/python tests/run_all.py`（用例数以当次输出为准；**SKIP 会让它退出 1**）；面板渲染冒烟由门禁自己跑（`tools/panel-*-smoke.mjs`，无浏览器时用最小 DOM 验页面脚本）。

### 概览中的节点地球仪

首次使用请点「球面选点」并在地球上指定运行机器的位置，或填写纬度、经度。
坐标仅保存在当前浏览器。拖动可旋转，悬停或轻触节点能播放往返路径，同址节点用列表切换。
链式端口可按端口选择。线路按当前配置和自动路径推算，不表示实时流量或实际回程路由。
3D 球优先用实测坐标（`/api/v1/nodes` 行顶层 `lat/lon` 或 `geo_source=measured`）；没有实测时才按节点名估算地区并标「估算」，仍无法定位的节点标「未定位」并保留在列表里。已定位/未定位数字与节点列表一致，估算数量单独列出，不把地区质心当实测。
陆地点阵来自 Natural Earth 1:110m land（公有领域），渲染不依赖外部地图服务。

浏览器冒烟在仓库根运行 `node tools/globe-smoke.cjs`，需 playwright-core 和 Chrome，
可用 CHROME_BIN 指定可执行文件。测试使用模拟接口，不操作真实端口。
