# mihomo-pool API 契约（RFC v2.1 / M0-1 基线）

> 基线 `master` `28b9c07`。本契约以 `server.py` 的路由与 `mihomo_mgr.py` 的响应形状逐条核对；
> M0-1 不改任何路由/响应/鉴权，M0-2 起用快照冻结。`tools/baseline_stats.py` 在当前基线复算：
> **35 条唯一 `/api/v1` 路径、36 个 method+path（13 GET + 23 POST，共用 `/api/v1/settings`）**。

## 1. 通用约定

### 1.1 鉴权与公开边界

- `MPOOL_TOKEN` 为空：不鉴权（`auth_state` 报 `required:false, weak:true`），所有请求放行。
- `MPOOL_TOKEN` 非空：**所有 `/api/*` 请求**（含 `/api/v1/auth`）需要 token，支持三选一：
  `Authorization: Bearer <token>`、`X-Token: <token>`、`?token=<token>`；未通过或缺失返回
  `401 {"ok":false,"error":"token 无效"}`。
  `MPOOL_TOKEN` 为 `.env.example` 公开示例值（`changeme`，大小写不敏感）时仍校验，但
  `auth_state` 报 `required:true, weak:true` 并给原因。
- 登录前可取/公开边界（不经过 `/api/` 鉴权）：
  - `GET /`、`GET /index.html`：面板 HTML；
  - `GET /health`：健康探针（公开）；
  - `GET /static/*`：静态资源（字体/css/js/svg/png）；用 `realpath` 限制在 `static/` 内，越界/扩展名
    不在白名单/文件不存在一律 404；字体长缓存，其余 `no-cache`；
  - `GET /local-node.yaml` 与 `GET /local-merged.yaml?url=...`：订阅下载边界（见 §2），
    与现有客户端地址契约绑定，不因未登录改变。
- 其他非 `/api/` 路径 404；`/api/*` 在鉴权后未匹配路由 404。

### 1.2 错误语义

- 统一错误体：`{"ok": false, "error": "<文本>"}`（`/api/v1/config/import_url` 转换失败额外带
  `ok:false,error,convert`）。
- 映射：`PoolError -> 409`、`ValueError -> 400`、其他异常 -> `500`（记录日志）。
- 路由内显式校验：缺字段/参数非法/JSON 解析失败/请求体非对象/body 过大 -> `400`；
  特定外部拉取失败在 `import_url` 为 400，`/local-merged.yaml` 拉取失败为 502。
- `pool_error` 的 409 典型语义：端口越界/被占用、条目/模式/成员非法、自动条目手写 409、
  `pick` 口上 `foreign`/`none` 拒绝给 `proxy_url`、链式实测不可受理条件、节点不存在等。
- `GET /api/v1/pick`（及 `assign`）传 `keywords` 或 `max_ms` 非空 -> 400（v2 不再支持旧参数）。

### 1.3 契约演进规则

- **只允许加法**：新增可选字段/只读端点可以；旧字段语义不可改变。
- 以下属于**必须主人批准的契约变更**（见 [`docs/APPROVAL_MATRIX.md`](APPROVAL_MATRIX.md) 第 5/6 项）：
  鉴权/公开路径边界（`MPOOL_TOKEN`、`/health`、`local-node.yaml`/`local-merged.yaml`、静态资源）、
  `settings.ipq_ipapi_key` 脱敏或不再原文返回、`status.state_write/state_errors/state_history`
  结构变化、既有响应加必现键/删键/改语义、`/api/*` 错误语义、启动命令/部署件变更。
- **冻结的旧字段**（M0-2 快照需冻结，M0-1 只记录）：
  - `GET /api/v1/status` 的 `status` 下：`settings`、`state_write`、`state_errors`、
    `state_history`、`core_health`、`auto_health`、`ipq_health`、`process`、`port_range`、
    `panel_version`，以及当前基线实际存在的 `logs`（内核日志健康；RFC §6.1 写作 `log_health`，
    见 §4 现状核对记录）、`history_usage`、`source`、`cache_*`、`runtime_ok`、`core_alive` 等；
  - `settings` 的 12 键（item 221 新增 `test_parallel`，默认 8、范围 1-64）与 `settings.ipq_ipapi_key` 原文返回；
  - `portentries` 条目的键集合（`port/name/mode/members/users/via/note/enabled/auto_country` 及
    视图追加字段）；
  - `sources` 字段（`id/name/url/enabled/order/sha256/sha256_short/size/imported_at/nodes` 等）；
  - `pick` 的 409 语义（口上 `foreign`/`none` 时不给 `proxy_url`）。
- **新增只读端点**（M3-3 实现，不进 M0-1）：`GET /api/v1/diagnose`、`GET /api/v1/decisions`
  （脱敏）；可选 `/events` 视需要。均为纯读、无副作用、无额外探测。

## 2. 非 `/api` 路由（公开/下载边界）

| 方法 | 路径 | 鉴权 | 请求 | 成功响应 | 错误/约束 |
| --- | --- | --- | --- | --- | --- |
| GET | `/`、`/index.html` | 公开 | 无 | 200 `text/html; charset=utf-8`（`index.html`） | — |
| GET | `/health` | 公开 | 无 | 200 `{"ok":true,"runtime_ok":<bool>,"nodes":<int>,"ts":<epoch>}`；`runtime_ok` 反映内核此刻是否应答 | 仅进程/内核健康，不因单条 listener 被占而失败 |
| GET | `/static/<path>` | 公开（登录前可取） | 路径 | 200 静态文件；按后缀设置 MIME（`.woff2/.woff/.css/.js/.svg/.png`）；字体长缓存、其余 no-cache | 越界/符号链接逃逸/非白名单后缀/文件不存在 -> 404 |
| GET | `/local-node.yaml` | 公开（下载边界） | 无 | 200 `application/octet-stream` 附件；把订阅文本写入 `configs/local-node.yaml` 并下载 | 一个能连上的节点都没有 -> `LocalNodeUnavailable` -> 409，不写盘 |
| GET | `/local-merged.yaml?url=<订阅地址>` | 公开（下载边界） | query `url` 必须 `http(s)://` | 200 附件合并后的本地节点订阅（Clash UA 拉取，带上限 `MAX_IMPORT_BYTES=10MB`） | 缺/非法 url -> 400；拉取失败 -> 502；超过 10MB -> 400 |

## 3. `/api/v1` 路由总表（35 路径 / 36 method+path）

> 除标注外全部在鉴权后；所有成功响应都含 `"ok": true`（除非该业务自身返回 `ok:false`）。

### 3.1 GET（13 条）

| # | 方法+路径 | 请求/查询 | 成功响应关键字段 | 错误/语义 |
| --- | --- | --- | --- | --- |
| 1 | `GET /api/v1/status` | 无 | `{"ok":true,"status":{...}}`；`status` 含 `runtime_ok,core_alive,last_error,mihomo_pid,controller,port_range{first,last,source},last_auto_test,node_count,port_entries,settings,source,cache_fresh,cache_measured,cache_usable,cache_ts,cache_age_s,cache_stale,mihomo_version,state_errors,state_history,history_usage,state_write,process,core_health,auto_health,ipq_health,logs,panel_version,auth{required,weak,reason}}`；`ipq_health` 除旧纯度字段外新增 `geo_enabled:true`、`ip_ttl_s` 与 `geo{enabled,last_run_ts,last_run_age_s,last_ok_ts,last_ok_age_s,failures,last_fail,last_status,last_run,last_skip,skipped_budget,skipped_cap,has_data,records,ttl_s,ip_ttl_s}`；新增 `node_chains{configured,effective,broken,chains[]}`（链式配置/生效/最近测速概要） | 只读；`panel_version`/`auth` 由路由层补齐；冻结字段见 §1.3 |
| 2 | `GET /api/v1/nodes` | `?keywords=<str>&dedupe=1\|0`（默认 `dedupe=1`） | `{"ok":true,"nodes":[...],"node_count":<int\|null>,"delays_ts":...,"delays_age_s":...,"ipq_health":{...},"ip_ttl_s":NODE_IP_TTL,"ipq_ttl_s":IPQ_TTL}`；`node_count` 是运行时实际可操作节点数（与 `dedupe=0` 行数、`status.node_count` 同源，不受关键词/dedupe 影响）；每行保留旧字段并新增顶层 `lat/lon/ip_ts/info_ts`（`lat/lon` 仅实测数值、缺为 `null`；`ip_ts/info_ts` 数值或 `null`；合并行同样带出）与节点级链式字段 `chain{via,path,configured_path,effective,status,error,delay_ms,path_source,measured_ts,hops}`（未配置为 `null`）、`chain_delay_ms`、`chain_path`（内核 `/proxies` 读回路径）、`path_source`、`chain_error` | 只读；`dedupe=1` 按出口 IP 合并；`available` 表示门限内可用；`geo`/`geo_source` 语义不变（实测优先、否则地区质心 `region:XX`）；链式路径来自内核 `/proxies`，失败时明确 `chain_error` 不把直连当成功；`delay_ms`/`tested` 来自可见延迟合并（`last_delays` 打底 + 本轮 `cache` 覆盖同名，`"x"`/`None` 均 `tested:true, delay_ms:null, availability:timeout`），scoped 测速不清其它节点，全量替换整批（item 228） |
| 3 | `GET /api/v1/portentries` | 无 | `{"ok":true, **port_entries_view()}`；含 `range{first,last,source}`, `entries`（每条 `port,name,mode,members,users,via,note,enabled,auto_country` + 视图字段 `alive,members_active,dropped_members,listener_ok,listener_state,listen_note,skip_reason,state/state_label,probe,...`）, `zones`, `delays_ts/delays_age_s` | 只读；单独此处 `zones` 带 `listener_state`（同一轮探测证据）；一轮只握手一次 |
| 4 | `GET /api/v1/listeners` | `?budget=<秒>`（可选，夹 0.5–10s） | `{"ok":true, ...listeners_view()}`；含 `core_up`, `listener_ok`（仅确认 `ok`；内核未应答为 `null`）, `listener_unknown`（列表）, `unchecked`（列表/`null` 状态）, `problems`（仅 `foreign/none`）, `listeners[{port,state,note}]`, `skipped[{port,kind,reason}]`, `budget_s` | 只读、不落盘、不 reload、不缓存；非数字 budget -> 400；`core_up:false` 时全部 `null` 进 `unchecked` |
| 5 | `GET /api/v1/zones` | 无 | `{"ok":true, **zones_view()}`；含 `enabled`, `threshold_ms`, `bindings`, `delays_ts/delays_age_s`, `zones[{code,label,members,total,threshold_ms,port,active,listener_state,listen_note}]`（单独调用无 listener 证据，后两字段为 `null`/`""`） | 只读 |
| 6 | `GET /api/v1/pick` | `?port=<端口>&key=<账号>`；`keywords`/`max_ms` 非空 -> 400 | `{"ok":true,"port","node","user","password","mode","sticky","proxy_url"}`；`proxy_url` 带凭据 `http://user:pass@host:port` | 409：无可用条目/端口不存在、端口条目不可用、口上 `foreign`/`none`（不给 `proxy_url`）、sticky 无账号/账号非法、运行时未就绪等；`unknown` 不拦截 |
| 7 | `GET /api/v1/assign` | 同 `pick`（旧兼容名） | 同 `pick` 参数和返回 | 同 `pick` |
| 8 | `GET /api/v1/settings` | 无 | `{"ok":true,"settings":{12 键原始值}}`（含 `test_parallel`） | `ipq_ipapi_key` 保持原文返回（v1 契约，不擅自脱敏） |
| 9 | `GET /api/v1/local` | 无（依赖 `Host`/`X-Forwarded-Proto`） | `{"ok":true,"local":{mixed_port,vless_port,cfws_port,uuid,node_name,public_ip,public_ip_ts,public_ip_age_s,domain,subscription_url,vmess_urls,snippets,nodes,note}}` | 解析不了公网 IP 时给空串/`null`，不编 0 |
| 10 | `GET /api/v1/config` | 无 | `{"ok":true,"source":source_meta_view(),"runtime_ok":bool,"last_error":str,"history":[files],"history_usage":{...}}` | 只读；最近 50 个历史（`HISTORY_LIST_LIMIT=50`）；不触发清理 |
| 11 | `GET /api/v1/sources` | 无 | `{"ok":true, **sources_view()}`；来源列表 + 节点数/进配置/测出延迟/门限内可用/文件状态 + `cron/next_run/next_run_at/last_attempt/last_attempt_at/last_run/last_run_at/last_status/last_error/last_diff` + `delays_ts/delays_age_s` + `timezone` + 顶层 `runtime_node_count`（运行时实际可操作节点数）/ `merged_total`（启用且可读来源的「进配置」合计；有启用来源读不到或缺字段为 `null`）/ `count_diff`（`runtime_node_count - merged_total`；任一边未知为 `null`）（空值诚实 null/空；旧记录缺字段宽容） | 只读 |
| 12 | `GET /api/v1/chains/suggest` | `?limit=N`（可选，默认 10；非数字按 10） | `{"ok":true, **suggest_chains(limit)}`；含 `alive,transits_used,needing,skipped_no_geo,no_candidates,not_improved,shown,targets[{...}],candidates_min,candidates_max` 等 | 只读；估算只作排序，真实值需 `chains/probe`；最多前 3 中转受 `TRANSIT_POOL=20` 池约束 |
| 13 | `GET /api/v1/auth` | 需要 token（校验通过才到路由） | `{"ok":true,"auth_required":bool,"nodes":int,"required":bool,"weak":bool,"reason":str}` | token 错/缺 -> 401；`auth_required` 为旧字段保留；结论与 `status.auth` 同一 `auth_state()` |

### 3.2 POST（23 条）

| # | 方法+路径 | 请求体/字段 | 成功响应关键字段 | 错误/语义 |
| --- | --- | --- | --- | --- |
| 1 | `POST /api/v1/nodes/test` | `{}`、`{"node":"<名>"}`、`{"nodes":["<名>",...]}`，或加 `"analyze_only":true`（配合 node/nodes，只做 IPQ/地理分析不重测） | 常规回执 `{"ok":true,"delays":{node:ms\|"x"},"count":len,"ipq":{...},"total","measured","usable","max_ms","delays_ts","delays_age_s","scope":[...],"chains":{...}}`；`analyze_only` 回执 `{"ok":true,"scope":[...],"ipq":{...},"analyzed":len}` | 立即全量（`{}`，group_delay + IPQ）或指定节点 scoped 测速（逐节点 `proxy_delay_detail`）；`count` 是有键数（含超时 `"x"`），`measured`/`usable` 分开口径；scoped 只更新目标节点，可见延迟中其它节点保留旧结果，全量替换整批（item 228）；`scope` 为本轮请求名单、`chains` 为链式测速/内核路径证据；非法/空名单 400，未知/停用节点 409；同一范围并发 single-flight 共享，不同 scoped 范围按 `settings.test_parallel` 受控并发（达到上限排队，等待超时 409），全量与任何 scoped 互斥 409，配置变更 409；`analyze_only` 缺 node/nodes 400；内部失败映射 409/500 |
| 2 | `POST /api/v1/nodes/disable` | `{"node":<str>,"disabled":<bool,默认 true>}` | `{"ok":true,"node","disabled","reload":{...},"saved":bool,"write":...}` | 缺 `node` -> 400；节点不存在/全禁用等 -> 409；重载失败回滚启用状态 |
| 3 | `POST /api/v1/settings` | settings 覆盖键（同 12 键，含 `test_parallel`、`country_bindings`） | `{"ok":true,"settings":{...},"zone_sync":<null\|{...}>,"saved":bool,"write":...}` | 校验失败（阈值/绑定/端口范围等）`PoolError` -> 409、非法值 `ValueError` -> 400；改分区设置会当场同步自动条目，`zone_sync` 说明结果；未动分区为 `null` |
| 4 | `POST /api/v1/portentries/save` | 条目 patch：`port,name,mode,members,users,via,note,enabled`（端口为身份） | `{"ok":true, **res}`（含条目/apply/saved/write 等） | 端口越界/被宿主占用（新建或停用→启用）/模式非法/成员不存在/自动条目手写 -> 409；保存/apply 失败恢复旧 entries 再保存；非法端口值 -> 400 |
| 5 | `POST /api/v1/chains/apply` | `{"plans":[...],"name_prefix":"链式","try_each":true}` 或 `{"pairs":[{"target","transit"}],"name_prefix":...}` | `{"ok":true, **res}`（建链式条目结果；后续用 `portentries/probe` 实测） | `plans`/`pairs` 至少一个，否则 400；成员/端口等非法 -> 409 |
| 6 | `POST /api/v1/chains/probe` | `{"target":<str>,"transit":<str>}` | `{"ok":true, **res}`；含 `reachable,status,latency_ms,path,path_source,path_note,temp,max_s,...`；`ok:true` 仅表示请求执行完，通不通看 `reachable/status` | 缺 target/transit -> 400；目标/中转不存在或停用 -> 400；无法受理条件（目标无测速值/中转不可用/内核不可用/配置拒绝）-> 409；不建条目、不写 port_entries/sources.json |
| 7 | `POST /api/v1/portentries/probe` | `{"port":<int>,"user":<可选>,"password":<可选>}` | `{"ok":true, **res}`；含 `ip,ms,user,listener_state,...`（结果记入该条目内存 `probe`） | 条目不存在/已停用/`listener_state` 为 `foreign`/`none` 等 -> 409；缺端口等 -> 400 |
| 8 | `POST /api/v1/portentries/remove` | `{"port":<int>}` | `{"ok":true, **res}` | 条目不存在/自动条目等 -> 409；非法端口 -> 400 |
| 9 | `POST /api/v1/portentries/toggle` | `{"port":<int>,"enabled":<bool,默认 true>}` | `{"ok":true, **res}` | 停用→启用先检查端口占用，占用 -> 409 且保持停用不写盘；自动条目手写 -> 409 |
| 10 | `POST /api/v1/portentries/repair` | `{"port":<int>}` | `{"ok":true, **res}`（只补缺的成员，sticky/specify 账号映射变化逐条回执） | 内核未就绪/名单未建立 -> 409（不把“没加载”当成员失效）；无候选等 -> 409 |
| 11 | `POST /api/v1/zones/sync` | 无必需字段（忽略 body） | `{"ok":true,"enabled","zones":<int>,"threshold_ms","removed":[...],"ports":{country:port},"applied":{...},"saved":bool,"write":...}` | 关闭状态只清自动条目（`zones:0`）；失败时回执可含 `ok:false,error` 并写 `last_error`（`ZONE_ERR_PREFIX`），回滚条目与绑定 |
| 12 | `POST /api/v1/zones/preview` | `{"threshold_ms":<可选 int>}`（缺省用设置阈值） | `{"ok":true,"threshold_ms","enabled","zones":[...],"entries":<int>,"ports":{...}}` | 阈值需 50–10000，非法 -> 409；**零写入**（不动 entries/settings/bindings、不 apply） |
| 13 | `POST /api/v1/reload` | 无必需字段 | `{"ok":true, **reload_res}`；含 `nodes,port_entries,skipped_entries,listeners,listener_problems,entry_reasons,delays_ts,delays_age_s,...` | 重新读合并来源、按条目重建 listener 并热重载；重载失败保留上一份可跑配置并返回错误（409/500 按异常类型） |
| 14 | `POST /api/v1/config/import_url` | `{"url":"http(s)://...","cron":<可选 5 段表达式>}` | `{"ok":true, **res, "reload":{...}, "convert":null}`（来源新增/更新回执 + reload；`source` 含调度字段） | URL 非 http(s) -> 400；非法或语法合法但永不匹配（如 `0 0 31 2 *`）的 cron 在拉取前 -> 400 可读且不拉取/不落盘/不覆盖；拉取失败 -> 400；>10MB -> 400；非 Clash 且转换失败 -> 400 `{"ok":false,"error":_convert_hint,"convert":{reason,detail,...}}`；JSON/body 错误 -> 400；刷新/重导入更新已有来源时保留已有 cron/调度字段 |
| 15 | `POST /api/v1/config/import_path` | `{"path":"<本机文件路径>"}` | `{"ok":true, **res, "reload":{...}}` | 文件不存在/非 Clash/超过 10MB -> 400；解析/保存失败按 PoolError 409 或 500 |
| 16 | `POST /api/v1/sources/remove` | `{"id":<str>}` | `{"ok":true, **res, "reload":{...}}` | 来源不存在等 -> 409 |
| 17 | `POST /api/v1/sources/toggle` | `{"id":<str>,"enabled":<bool,默认 true>}` | `{"ok":true, **res, "reload":{...}}` | 来源不存在等 -> 409 |
| 18 | `POST /api/v1/sources/refresh` | `{"id":<可选 str>}` | `{"ok":true,"results":[{id,ok,nodes?,action?,saved,write,convert?,cron,next_run,next_run_at,last_attempt,last_attempt_at,last_run,last_run_at,last_status,last_error,diff?,same_content?}],"reload":{...}\|null,"saved":bool,"write":...,"diff":{added_count,removed_count,unchanged_count,analysis{requested,analyzed,failed,status,reason,skipped_budget,skipped_cap}},"trigger":"manual"}` | 只刷新有 URL 的来源；指定 id 无 URL/没有任何可刷新来源 -> 400；单条失败在 `results[].ok=false`+`error`，刷新后重载失败 -> 200 `ok:false,error,results`；失败保留旧来源/合并内容并推进 `next_run`；单来源单飞、每批合并/reload 一次；diff 新增/删除/未变与新增节点分析摘要（item 209）；多来源同批刷新时每来源 `diff.analysis` 只统计该来源本次新增（未变来源 requested=0/status=none），顶层 `diff.analysis` 保持整批聚合 |
| 19 | `POST /api/v1/nodes/bulk` | `{"nodes":[...],"disabled":<bool,默认 true>}` | `{"ok":true, **res, "reload":{...}}` | `nodes` 非数组 -> 400；未知节点/全禁用 -> 409 |
| 20 | `POST /api/v1/nodes/export` | `{"nodes":[...],"filename":<可选 str>}` | `{"ok":true, **res}`；含 `filename,content,count`（导出独立 Clash 配置，`proxies`+`PROXY`+`MATCH,PROXY`，不含 listeners/`POOL-*` 组） | `nodes` 非数组 -> 400；名字不存在/仅 proxy-providers 无法拆分 -> 409 |
| 21 | `POST /api/v1/history/restore` | `{"file":<str>}`（只取 basename，限定 `configs/history/`） | `{"ok":true, **res, "reload":{...}}` | 历史文件不存在 -> 400；恢复本身新增一份留档语义保留 |
| 22 | `POST /api/v1/nodes/chain` | `{"node":<目标>,"via":<中转>}` 配置/修改；`{"node":<目标>,"via":"","clear":true}` 或 `via` 空清除 | `{"ok":true,"node","via","cleared","chain":{...}\|null,"chains":{...},"saved":true,"write":null,"reload":{...}}` | 缺 `node`/`via` 类型错/目标=中转/成环/超 4 跳 -> 400；目标/中转不存在或停用、由 proxy-providers 提供无定义、写盘/reload 失败（回滚） -> 409；写盘失败记入 `state_write`；成功后 reload 生效 |
| 23 | `POST /api/v1/sources/cron` | `{"id":<来源 id>,"cron":<5 段表达式或空串>}`（或 `{"id":...,"clear":true}`） | `{"ok":true,"source":{...含 cron/next_run/last_attempt/last_run/last_status/last_error/last_diff...},"cron","next_run","next_run_at","saved":bool,"write":...}` | 缺 `id`/缺 `cron`/非字符串 -> 400；非法或永不匹配的 cron -> 400 可读原因且不落盘不改原配置；来源不存在/非 URL 来源 -> 409（本地文件/粘贴来源不支持 cron）；写盘失败回滚内存并回 `saved:false`/`write`（item 209） |

## 4. 现状核对记录（M0-1 实测，不改方案目标）

- `tools/baseline_stats.py` 在 `28b9c07` 上输出：`server.py` 1047 行；`/api/v1` 唯一路径 33；
  GET 13 + POST 21 = 34 method+path；共用路径 `/api/v1/settings`。与 RFC §0/§6.1 一致。
- **命名偏差（记录，不改运行代码）**：RFC §6.1 冻结字段清单写 `status` 的 `log_health`，当前
  `mihomo_mgr.py::Pool.status()` 实际下发的键是 **`logs`**（`st["logs"] = self.logs_view()`，
  `logs_view()` 内含 `mihomo.{...}` 日志健康字段）；`log_health` 是内部进程态字典名。M0-2 冻结
  快照应以当前实际响应（`logs`）为准，若要让字段名对齐 RFC 需作为契约变更请主人批准。
- **`/api/v1/auth`**：当前实现中它也在 `_authed` 之后（鉴权失败 401），不是免鉴权端点；RFC 表述
  “`/api/*` 未鉴权 401；`/api/v1/auth`” 指该路由用于校验/返回鉴权结论，不是公开路由。
- **公开下载边界**：`/local-node.yaml`、`/local-merged.yaml` 实际在鉴权检查前返回（与客户端既有
  地址契约一致）；`/health`、`/`、`/index.html`、`/static/*` 同为登录前可取。
- **`status.auth`** 与 `panel_version` 是路由层补齐字段（在 `Pool.status()` 之外）；冻结时需连同
  它们一起快照（`auth` 字段与 `/api/v1/auth` 同一 `auth_state()` 结论）。
- **口径确认（Monorepo 专家 2026-12-17）**：冻结实际响应键 `status.logs`（不改名 `log_health`，
  后者仅内部进程态名）；`/api/v1/auth` 在 `_authed` 后（token 缺失/错误 401）；`/local-node.yaml`、
  `/local-merged.yaml`、`/health`、`/`、`/index.html`、`/static/*` 登录前可取；公开下载/静态边界按实际。
- 新增只读端点 `/api/v1/diagnose`、`/api/v1/decisions` 目前**不存在**（M3-3 实现），不纳入当前
  33 路径统计，也不得在 M0-2 快照中伪造。
- **M0-2 快照落点（2026-12-17；item 209 起更新为 35 路径 / 36 method+path）**：`tests/test_contract.py` 用进程内 `server.Handler` +
  `FakePool` 夹具 + 临时根目录冻结 35 路径 / 36 method+path 的关键成功字段存在性与类型、
  关键失败码、鉴权边界与 `/static/*`、`/local-*.yaml` 公开下载边界；快照文件为
  `tests/fixtures/api_contract_snapshot.json`。形状匹配只要求快照里的旧键存在且类型匹配，
  响应新增字段不失败（只允许加法）；旧键缺失/改型会红。`tests/test_architecture.py` 的
  路由守卫把 `server.py` AST 路由与快照及本文 §3 路由表逐项对照，状态文件清单守卫与
  `docs/STATE_MIGRATION_MATRIX.md` 对照。
- **M0-2 现状核对（按当前实际行为冻结，不改生产代码/契约目标）**：
  - `GET /api/v1/portentries`：条目视图实际字段含 `bind_note`，**不含** `listen_note`
    （`listen_note` 在分区 `zones` 行上）；快照按实际字段冻结。
  - `POST /api/v1/nodes/bulk`：路由实现为 `body.get("nodes") or []`，所以 `nodes` 为假值非数组
    （如 `""`、`{}`、`0`）时会被当成空数组并走 `PoolError` → **409**；真值非数组（如 `"x"`）才
    返回 **400**。本文 §3.2 原写「`nodes` 非数组 → 400」，M0-2 快照同时冻结了这两种实际
    行为（`nodes_bulk_bad_type_400` / `nodes_bulk_falsy_non_array_409`），未改生产代码。
- `GET /api/v1/listeners`：`unchecked` 与 `listener_unknown` 实际是端口号数组（`[int]`），
  不是对象数组；`problems` 是 listener 对象数组（`{port,state,note}`）；快照按实际类型冻结。
- `GET /api/v1/chains/suggest`：实际响应在本文列出的字段之外还带 `max_ms`、`delays_ts`、
  `delays_age_s`（只加字段，不改变旧字段语义）。
- **item 206（PR-B 节点地理）**：`ipq_enabled` 仍只控制四源纯度评分（`enabled` 字段仍是它），
  节点出口 IP / 地理（国家/城市/经纬度）分析独立于它始终运行并复用 `runtime/ipq.json`
  三键；`/api/v1/nodes` 行新增顶层 `lat/lon/ip_ts/info_ts`，`/api/v1/status` 的
  `ipq_health` 新增 `geo_enabled`、`ip_ttl_s` 与 `geo` 子视图（纯加法；旧字段/旧快照仍成立）。
  `quality` 对「纯度关闭、只采地理」的记录是新形状：带 `ip/country/city/lat/lon/isp/as/
  proxy/hosting/mobile/ts/ip_ts/info_ts`，纯度字段为 `score:null,kind:"",score_parts:0,sources:[]`；
  同 IP 的旧纯度记录会被保留（其 `info_ts` 不被地理刷新改写），旧客户端读到 `quality.lat/lon` 仍可用；
  纯度关闭时顶层纯度账本（`last_run_ts/last_ok_ts/failures/last_fail/last_run` 等）保持不变，地理运行只更新
  `geo` 子视图。
- **item 206 追加修复（慢/超时节点出口 IP 探测）**：`ipq_health.geo` 纯加法新增只读字段
  `node_failures`（dict，空为 `{}`；节点名 → `{ts, age_s, reason, tried:[{endpoint, error}]}`），
  记录这一轮探过但没拿到出口 IP 的延迟节点的失败原因、尝试过的 HTTP/HTTPS 回退端点及最后错误类别
  （超时 / HTTP 状态 / 连不上 / 回执不是 IP / 回执为空）；属于进程态 `ipq_health`，**不写入**
  `runtime/ipq.json`（三键结构不变），成功/删除/不再有延迟时从映射移除；`/api/v1/nodes` 与
  `/api/v1/status` 带的是同一份视图，节点行顶层字段语义不变。轮级 `last_fail.reason` /
  `last_run.reason` 区分「这一轮没有探到 N 个节点的出口 IP」与「另有 M 个节点因时间预算这一轮没轮到」；
  `skipped_budget` 只数未启动探测的节点，探过失败记在 `node_failures`。端点固定 5 个
  （HTTP/HTTPS 混合），单次超时 8–15s 按已知延迟 3× 放宽，每节点总尝试上限 16.5s，全局仍受
  `IPQ_BUDGET_S=45s` 约束；失败不编造/不覆盖旧记录/不写成功缓存，下一轮重试。
- **item 207（PR-C 节点级链式）**：新增 `POST /api/v1/nodes/chain`（路由计数由 33 路径 / 34 method+path
  有意更新为 **34 路径 / 35 method+path（13 GET + 22 POST）**）与状态文件 `runtime/node_chains.json`
  （`{"chains": {目标: {"via": 中转, "updated_ts": ...}}}`）；`POST /api/v1/nodes/test` 支持 `node`/`nodes`
  过滤并新增 `scope`/`chains`；`GET /api/v1/nodes` 行新增 `chain/chain_delay_ms/chain_path/path_source/chain_error`；
  `GET /api/v1/status` 新增 `node_chains`。配置链式会写入运行配置的 `dialer-proxy`，所有引用该节点的端口条目/
  `GROUP_PROBE` 走链式；端口条目 `chain` 模式显式 `via` 优先于落点节点级链式；链式测速路径只认内核
  `/proxies` 读回的 `dialer-proxy`（`path_source=kernel`），失败态明确报错不静默退直连。旧字段/旧语义全部保留。
- **item 209（PR-D 订阅 cron + 节点 diff）**：新增 `POST /api/v1/sources/cron`，路由计数由 34 路径 / 35 method+path
  有意更新为 **35 路径 / 36 method+path（13 GET + 23 POST）**。`GET /api/v1/sources` 顶层新增 `timezone`，每行新增
  `cron/next_run/next_run_at/last_attempt/last_attempt_at/last_run/last_run_at/last_status/last_error/last_diff`
  （空值诚实 `null`/`""`，旧记录缺字段宽容读成未设置/未运行）；`POST /api/v1/config/import_url` 可选 `cron`
  （拉取前校验语法与可调度性，非法/永不匹配 400 不拉取不落盘）；`POST /api/v1/sources/refresh` 每项新增调度字段与 `diff`（含该来源 `analysis`，顶层为整批聚合），
  顶层新增 `diff`；`POST /api/v1/sources/cron` 见 §3.2 #23。`configs/sources.json`
  新增同名字段，旧格式宽容；状态迁移矩阵与快照同步。`ipq.json` / `last_delays.json` /
  `disabled_nodes.json` / `node_chains.json` 仍是既有文件，刷新 diff 删除节点时清理对应记录（不放宽旧守卫）。
- **item 210（退回修复：来源一致性 / 诚实计数）**：不新增路由（仍 35 路径 / 36 method+path），只做加法字段：
  `GET /api/v1/nodes` 新增 `node_count`（运行时实际可操作节点数，与 `dedupe=0` 行数、`status.node_count` 同源）；
  `GET /api/v1/sources` 顶层新增 `runtime_node_count`、`merged_total`、`count_diff`（来源进配置合计与运行时
  不一致时可直接看出差异，缺字段/读不到为 `null`）。节点页总节点数改读运行时实际数，来源合计只用于核对；
  启动自愈/导入事务/刷新回滚失败不留半套来源，`source.yaml`/`source_meta`/`sources.json`/来源文件/旧运行配置回到事务前。
  快照已同步新增字段，旧字段语义不变。
- **item 217（上线后生产只读 postcheck）**：新增 `tools/prod_postcheck.py`（零依赖 stdlib、只读 GET、
  不改任何路由/响应/契约/生产状态）与默认基线 `tools/prod_postcheck_baseline.json`（只含端口段/端口/名称/模式/计数/
  健康等非敏感结构，不含订阅 URL/token/密码）。它按本契约与当前实测只读核对：`/health`（`ok/runtime_ok/nodes`）；
  `/api/v1/status`（`{ok,status}` 包层取 `status`：`runtime_ok/core_alive/state_errors/node_count/port_entries/port_range/`
  `settings.ipq_enabled/panel_version{source=image,commit,dirty=false}/ipq_health{enabled,geo_enabled,quality_records,`
  `geo{last_status,last_run{status,reason,quality_updated},records,failures,node_failures}}`）；
  `/api/v1/sources`（顶层 `runtime_node_count/merged_total/count_diff`、每行 `file_state/file_error/nodes/loaded_count/`
  `merged_count/cron/next_run/last_status/last_diff.analysis`）；`/api/v1/nodes?dedupe=0`（`node_count`；有整数
  `delay_ms` 的节点含 `availability=timeout` 必须有实测 `ip/country/city/lat/lon/geo/geo_source=measured/ip_ts/info_ts`；
  `quality` 与 geo 计数交叉一致）；`/api/v1/listeners`（`core_up/listener_ok/listener_unknown/problems/unchecked/skipped/`
  `listeners/range`）；`/api/v1/portentries`（`range/entries` 的端口/名称/模式/成员数/listener/listener_state/probe）。
  端点与字段路径可经 `--profile-json`/`--field-map` 覆盖；缺字段/未知值/部分失败/超时/401 fail-closed。
  仅加说明与链接，不改契约行为；检查项与负例红绿见 `docs/plan/item217-postcheck.md`。
- **item 225（postcheck 端口条目 probe 基线修正）**：仅改只读工具/默认基线/测试/文档，不改任何路由、
  响应、契约或生产状态。`/api/v1/portentries` 的 `probe` 是进程内缓存（重启清空、未 probe 时返回 `{}`），
  NAS 自动上线只探一条启用条目（22001）；默认基线仅对 22001 保留 `probe_ok:true`，22002/22003 不再要求
  `probe_ok`。`check_portentries_baseline` 仍要求 `probe` 字段存在且为 dict、`probe.ok` 出现必须为 bool、
  `probe.ok=false` 永远 FAIL、基线要求 `probe_ok` 而实际缺 `probe.ok` 仍 FAIL；`probe` 非 dict、其他
  listener/name/mode/enabled/成员数/listener_ok/listener_state/status.port_entries 校验一条不松。
  检查项、影响面与红绿见 `docs/plan/item225-postcheck-probe-baseline.md`。
- **item 226（后台自动测速 geo 跟随补齐）**：不新增/改路由、字段名或响应形状，只改刷新路径：`_auto_loop`
  全量 `refresh_delays()` 后若首轮 geo 非 ok、有 `skipped_budget`/`skipped_cap` 或仍有延迟节点缺实测
  IP/geo，会按前端 item 221 `analyze_only` 同一语义调用 `check_ip_quality(scope=刚测出的有延迟节点)`，
  最多 2 次 follow-up（总 3 遍，无进展即停），不重测延迟；结果自然落到既有 `ipq_health.geo` 与
  `/api/v1/nodes` 行字段（`ip/country/city/lat/lon/ip_ts/info_ts/geo_source`），`runtime/ipq.json`
  三键结构不变。`ipq_enabled=0` 时只更新 geo/ip，顶层纯度账本与旧 `node_quality[*].info_ts` 不动；
  真实探测失败/仍被截断如实保留 `partial`/`fail` 与 `node_failures`/原因，不伪造 ok。日志新增
  `auto-geo follow-up i/2: ...`；手动 `refresh_delays()` 与前端 `analyze_only` 行为不变。
  根因、影响面与红绿见 `docs/plan/item226-auto-geo-followup.md`。
