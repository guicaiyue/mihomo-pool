# 面板上每个数都有时刻了，唯独整页没有

前面十几轮（item 58→92）都在给**单个数字**配时刻：测速是哪一轮、出口 IP 与纯度各是
哪次探的、端口条目徽标按哪一轮延迟判的、缓存是几小时前的、自动重启之后那次逐口核对
是什么时候做的。这一轮是这一族的最后一层：**这份页面本身是几时取的**。

## 三个现象

| 现象 | 以前的表现 | 后果 |
|---|---|---|
| 面板没有定时刷新 | `refresh()` 只在进面板与每次动作之后跑（`index.html` 里没有一个 `setInterval` 在拉数据） | 一张开了两小时的标签页上「运行中」「端口 20001：ok」都是两小时前那次取数的结论，页面上没有一个字说这是旧的 |
| 取不到数时什么都不变 | 只弹一个 3.2 秒就消失的 toast（「加载失败: …」），卡片、表格、绿点保持上一次成功的值 | 绿点 `.dot.on` 是「此刻内核在应答」的**结论**，那一刻它只说明「上一次成功取数时内核在应答」 |
| Token 失效当成普通失败 | `api()` 抛「HTTP 401」，各调用点 toast 一句，页面继续停在旧数据上 | 换了 `MPOOL_TOKEN` 或清了 localStorage 之后，用户看不出是「面板坏了」还是「真的没事」 |

连带修掉的一处：`refresh()` 整段在一个 `try` 里，`/api/v1/settings` 一失败，后面的
`buildApi()` 与 `loadPortEntries()` 都不跑了——状态明明取到了，端口条目却停在上一份。

## 判据（与前十几轮同一条）

一个数由哪一批数据算出来，就必须把那批数据的时刻一起给；**给不出就说不知道，绝不
假装此刻**。绿点、卡上的「运行中」、「端口 20001：ok」都是结论，结论必须有出处。

## 改法

- `LAST_LOAD`（最近一次**成功**的 `/status` 取数时刻，秒）与 `LAST_FAIL`（最近一次失败
  的时刻 + 照抄的异常文案）是本页唯一那本账。
- `freshnessText(loadedAt, failure, now)` 三种状态分开说：
  - 取到：`数据取于 14:32（刚刚）` / `（30 分钟前）`——年龄走服务端那把尺 `ageText`；
  - 这次没取到、以前成功过：`这次没取到数据（上次成功 14:02，30 分钟前）：<原因>`；
  - 从没取到过：`还没有取到数据`——**不写「0 秒前 / 刚刚」**，那读起来正是「此刻」。
- `dotClass(runtimeOk, failure)`：取不到一律 `dot stale`（空心，形状也变，不只是颜色），
  取到才按 `runtime_ok` 给 `dot on` / `dot`（红）。
- `paintFreshness()` 一处画那行字与绿点；`refresh()` 的**成功与失败两条路**都调它。
- 顶栏那行可点（`data-act="refresh-all"` → `refreshAll()`）：重新取一次。**不做定时轮询**：
  `/api/v1/portentries` 会逐个端口做一次 SOCKS5 握手（整次 2 秒预算）、`/api/v1/status`
  每次都要探一次内核控制口，拿它们当轮询就是让面板自己不停敲内核。
- 进面板时起一个 `setInterval(paintFreshness, 10000)`：**只重画那行字，不发请求**。
  年龄要随时间自己变长，否则一小时后那行还写着「30 秒前」——换了个地方继续说假话。
- `api()` 里 `r.status === 401` → `tokenExpired()`：清掉本机 token、回登录层、写明是
  Token 的事。服务端那边确实是 `_error(401, "token 无效")`（`tests/test_api.py` 已钉）。
- `refresh()` 拆成两段：`/status` 决定成败（记进那本账），`/settings` 单独 `try`，
  它失败只 toast 一句，后面的 `loadPortEntries()` / `buildApi()` 照跑。

## 两条边界

1. **「还没取到」和「这次没取到」是两句话**：前者没有「上次成功」，所以那句里不许出现
   时刻；后者必须先把失败说出来，再说上次成功的时刻与年龄——只写年龄会被读成「刚取的」。
2. **绿点不是装饰**：它以前由 `refresh()` 自己拼 `className`，现在只由 `dotClass` 一处
   决定。判据多一份实现，就多一个两处打脸的地方（item 83/84 的教训）。

## 门禁

- `tools/panel-freshness-smoke.mjs`（新，进了 gate）：最小 DOM + 真跑面板脚本，假服务端
  给出四条路——取到 / 这次取不到 / 从没取到 / 缓过来，外加设置失败与 Token 失效，
  以及「那个定时器只能重画、不发请求」。
- `tests/test_panel_js.py::TestPageFreshness`：三种状态与绿点的逐值断言（node 真跑
  `freshnessText`/`dotClass`），以及接线断言（`refresh()` 失败路径必须重画、成功路径必须
  清 `LAST_FAIL`、`refresh()` 里不许再拼 `#dot` 的 class、`enterPanel` 的定时器只调
  `paintFreshness`、`api()` 认 401、`tokenExpired()` 清 token 并回登录层）。
- 全量 `tests/run_all.py` **569/569**；`node tools/ui-audit.mjs` 52 pass / 0 fail；
  `node tools/contrast-check.mjs` 42/42。
- **变异 11 处各自红**：绿点在取不到时仍亮 / 失败路径不重画 / 失败被画成「刚取的」/
  成功后不清 `LAST_FAIL` / 401 不特殊处理 / 定时器改成 `refresh` / 不知道时写「0 秒前」/
  `refresh()` 自己再拼一次 `#dot` / 设置失败后不取端口条目 / 定时器少了 10 秒 / 空态写「刚刚」。
- **真服务端跑过一遍**（`server.py` 的真 HTTP Handler + 假池子，随机端口，node 侧用真
  `fetch`）：好 token → `数据取于 10:50（刚刚）`、`dot on`、真实 200；坏 token → 真实
  **401** → `这次没取到数据（上次成功 10:50，刚刚）：Token 已失效（HTTP 401）`、
  `dot stale`、登录层弹出、本机 token 清掉。

## 记法

- 「每个数都有时刻」这条线真正收尾的标志不是“每个字段都带 ts”，而是**页面自己也有
  一个时刻**：否则前面那些时刻全被读成「这批数是刚刚取的」。
- 取不到数的时候，最坏的做法是让页面保持不变——用户看到的不是「未知」，而是「一样」。
  空态、失败态、成功态必须是三句不同的话，而且失败态要带「上一次是什么时候」。
- 判据只有一个来源（`dotClass`）：`refresh()` 里再写一次 `className`，
  两份实现迟早有一份先漂移，而漂移的那一份永远是「绿」的那一侧。

## 补（item 94）：一次 refresh 只取一次 `/api/v1/portentries`

上一轮给「整页」配上时刻时，用真服务端把 `refresh()` 的请求序列列了一遍，顺手看见了
一件事：**一次刷新把整页最贵的那个请求打了两遍**。

- `loadPortEntries()` 取一份：它要画条目表、分区表、概览卡（那份里带着每个口的
  `listener_state`）；
- `buildApi()` 自己又 `fetch` 一遍：它唯一的用途是从条目里挑一条「照这段能跑通」的端口
  拼进示例命令（item 86）。

而 `/api/v1/portentries` 是整页最贵的：`port_entries_view()` 会**逐个端口**做一次 SOCKS5
握手（整次 2 秒预算）。所以每按一次「刷新」、每次动作后那次 `refresh()`，都白多打一轮
逐口握手——换来的只是一张示例。

改法：`loadPortEntries()` 把拿到的那份 payload `return` 回去，`refresh()` 转手给
`buildApi(d)`。`buildApi` 不再自己 fetch，只认这一份。

**「拿不到」这条路没有丢**（这是这条线的老毛病：修一处顺手把失败语义修没了）：
`buildApi` 收不到 payload（`null`）时说「这次没拿到端口条目列表」，示例端口是占位符
`<port>`——不为了补一张示例再打一轮握手，也不退回一个写死的端口号（那是 item 86 修掉的）。

门禁两条：

- `tools/panel-freshness-smoke.mjs` 第 8 段：假 fetch 记每一个路径，一次 `refresh()` 之后
  `/api/v1/portentries` 必须**恰好 1 次**；把条目接口改成 500 再跑一遍，仍然只许 1 次，
  且示例正文里要出现「这次没拿到端口条目列表」、不许出现 `20001`。
- `tests/test_panel_js.py::TestApiSamplesUseServerRows::test_a_refresh_fetches_portentries_once`：
  按 `panel_function()` 抽出的**真实源码**钉接线——`buildApi` 里不许再出现
  `/api/v1/portentries`，`refresh()` 必须是 `loadPortEntries().then(d=>buildApi(d))` 且不再
  有独立的一次 `buildApi()`，`loadPortEntries()` 必须 `return d`。

变异（把第二遍 fetch 加回 `refresh()` + `buildApi`）两处一起红：冒烟报
「实际 2 次：/api/v1/status /api/v1/settings /api/v1/portentries /api/v1/local /api/v1/portentries」，
接线断言同时红。

**记法**：判「一次刷新打了几遍」不能看代码里写了几处 `fetch`——中间隔着两层 `await`，
真数只有让假服务端把路径记下来才数得准；而这类重复往往**不是逻辑重复，是职责重复**：
一个为了画表、另一个只为了挑一个数字，两边都以为自己该去取。

## 补（item 95）：一次「改条目」的动作也只取一次 `/portentries`

上一节修的是「一次 `refresh()` 打两遍」，同一族往上一层还在：**一次用户动作**也打两遍。

`savePortEntry` / `toggleEntry` / `removeEntry` 三个处理器都写成

```js
loadPortEntries(); refresh();
```

而 `refresh()` 自己也会 `loadPortEntries()`——于是一次「保存」/「启用」/「删除」产生两次
逐口 SOCKS5 握手（每次 2 秒预算），而且第二次是在第一次之后紧接着又一轮。

**那段写法不是没理由的，别一删了事**：`refresh()` 先取 `/status`，失败就整段 `return`。
只靠 `refresh()` 的话，控制口抖一下端口表就不重画——而用户刚按完「保存」，最想看的恰恰是
这张表（「我这个口到底建成了没有」）。

改法：`refreshAfterPortsChange()` 把两件事隔开——

1. 自己取一次 `/portentries`（`await`），画表、把 payload 交给 `buildApi`；
2. `refresh({skipPorts:true})` 负责整页状态，跳过那条请求。

于是：一次动作一次握手；`/status` 成功还是失败，端口表都按**新的** listener 证据画出来。

门禁：

- `tools/panel-freshness-smoke.mjs` 第 9 段：调**真的处理器** `toggleEntry(...)`（不是那个
  helper——否则「把重复调用加回处理器」会从断言底下穿过去），数 `/portentries` 必须恰好 1 次；
  再把 `/status` 弄成 `ECONNREFUSED` 跑一遍，仍然只许 1 次，且 `#ports-body` 必须被重画
  （把上一次的表清空再跑，靠「表里有内容」判它真画了，而不是停在上一次的样子）。
- `tests/test_panel_js.py::TestApiSamplesUseServerRows::test_a_port_entry_action_fetches_portentries_once`：
  三个处理器里不许再出现 `loadPortEntries()` / `buildApi(`，必须走 `refreshAfterPortsChange()`；
  helper 与 `refresh(opts)` 的 `skipPorts` 分支各自钉住。

变异（三个处理器改回 `loadPortEntries(); refresh()`）两处一起红：冒烟报
「一次动作只许取一次 /portentries（实际 2 次：/api/v1/portentries/toggle /api/v1/portentries
/api/v1/status /api/v1/settings /api/v1/portentries /api/v1/local）」，接线断言同时红。

**记法**：问「这条请求打了几遍」，量词要挑对——「一次 refresh」「一次动作」「一次进面板」
是三个不同的量词，修好了其中一个，另外两个还在。而且重复常常是**在别人的设计上补洞**补出来的：
这里第二次调用是为了「/status 失败也别让表停在旧样子」，所以正确的修法不是删掉它，
而是把「取数据」和「整页刷新」拆开。
