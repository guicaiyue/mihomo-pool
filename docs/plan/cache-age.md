# 「缓存」卡的两个假话：分子比总大的可用数、不知道是哪一刻的测速

base = `origin/master` `8297003`（PR #57 已合）。前置：item 50/51 把「measured 当 usable」
修好了，item 71 把概览的条目卡接到 listener 证据上；这一轮修的是同一张卡上剩下的两件事。

## 现象一：`4/2 可用`——分子比分母大

`status()` 里 `auto_test_counts(cached, max_ms, disabled=...)` **没传 `names`**，
于是统计按缓存键走；而 `_auto_loop` 传了 `names=self.node_list`。两份数据不是一回事：
`runtime/last_delays.json` 是**上一轮测速**写下的，换订阅 / 删节点之后里面还留着旧名字。

实测（真 `Pool`，只 mock 控制口）：

```
node_list = ["now-1", "now-2"]，缓存里还有旧订阅的 gone-1 / gone-2
→ node_count 2，cache_usable 4          # 面板 cacheCardText 渲染成「4/2 可用」
```

`cache_fresh`（有记录数）同样按缓存键数，所以连「记录数」也说多了。

**修法**：三个数都只数 `node_list` 里的名字（与自动测速同一个口径，`names=names`）。
对不上名单的记录**不丢掉也不混进来**，单独报 `cache_stale`——和端口条目的 `dropped_members`、
`/listeners` 的 `skipped` 同一个道理：不见了的东西要看得到，但不能算进现在的数。
`cache_usable <= node_count` 从此是恒等式（分子比总大这件事不用再靠人眼发现）。

## 现象二：不知道这批数字是哪一刻的

`_visible_delays()` 三级来源：ttl 内结果 → 本轮已有结果 → **上次落盘结果**。前两级是本进程刚测的，
第三级是上一个进程留下的，可能是几分钟前，也可能是几天前，而对外长得一样（面板一律写「缓存」）。
`last_delays.json` 里只有「节点名 → 延迟」，没有任何时间字段，所以那个「多久以前」根本无从得知。

线上每次**上线**都会重启容器，重启后到首轮测速之间正是这段时间：

```
last_auto_test = None      → 「上次测速：等待首轮…」
cache_usable   = 5/301     → 「5/301 可用」        # 其实是重启前那一轮的数字
```

**修法**：

1. `_load_last_delays()` 返回 `(结果, 时间)`，时间取**文件 mtime**（对这个文件来说，mtime 就是
   上一次把整轮测速写下来的那一刻）；文件没有 / 空 / 不是 dict → 时间 `None`，不拿「现在」冒充。
2. `refresh_delays()` 每轮把 `last_delays_ts` 设成**这一刻**——时间跟着「正在用的这份数据」走，
   而不是跟着文件走：写盘失败只意味着「重启后退回上一份」，不影响这批数字的年龄。
3. `status()` 给 `cache_ts`（epoch）/ `cache_age_s`（秒）/ `cache_stale`（条数）；
   **给不出时间时两个都是 `null`**，不许写 0（0 =「刚测的」）。
4. 面板「缓存」卡副行改成 `缓存 · 40 分钟前测的 · 64 个有测速记录`；没有记录时正文写 `—` +
   「还没有测速记录」，**不再画一个 `0/0 可用`**（0/0 那种「全绿」观感正是这一族以前骗人的方式）。
5. 「上次测速」卡的时刻跨天时补上 `月/日`：以前一律 `toLocaleTimeString()`，三天前的 `03:41:12`
   看着还像今天早上。

## 同一份旧缓存在替别的决定背书

`_country_groups()`（分区成员/预算）与 `suggest_chains()`（中转排序）读的都是 `self.last_delays`。
它们给的是**结论**，不是数字：`GET /api/v1/zones`、`POST /api/v1/zones/preview`、
`GET /api/v1/chains/suggest` 三个回执因此都带 `delays_ts` / `delays_age_s`，
面板在三处都写「按 N 分钟前的测速算的」（设置页阈值提示、端口页分区提示、链式推荐提示）。

`pick` **不在此列**：v2 起它只认条目成员，不看延迟（成员是你在条目里选的），
所以没有「按旧延迟递地址」这回事——这条边界写在 `pick()` 的 docstring 里。

## 门禁

`tests/test_mgr.py::TestCacheFreshness`（8 条，真 `Pool` + 真临时目录）：

- 只数名单里的节点（那条 `4/2 可用` 的反例）；`cache_usable <= node_count`；
- 对不上名单的记录进 `cache_stale`；名单一致时 `cache_stale = 0`；
- 落盘时间 = 文件 mtime（回退 `os.utime` 到 3 小时前）；
- **时间未知时报 `null`**，不是 0；空文件 / 非 dict 不算一次测速；
- 真跑一轮 `refresh_delays()`（控制口 mock）→ 时间 ≥ 测速开始、`cache_age_s ≈ 0`；
- 文件是 3 小时前的、但这个进程刚测过 → 报「刚刚」（时间跟着数据走，不跟文件）。

`tests/test_mgr.py::TestCountryZones` / `TestChainSuggest` 各加一条：三个回执带同一份
`delays_ts` / `delays_age_s`，未知时都是 `None`。

`tests/test_panel_js.py`（真 node 跑 `index.html` 里的函数）：「缓存」卡副行带年龄、
未知时间不许出现「0 秒前」、没有记录不许写 `0/0`、旧记录单独说、跨天补日期、
分区提示与链式提示带依据时间且不知道时不编。

**变异**（11 处各自红）：status 不传 `names` / 加载不取 mtime / 未知年龄写成 0 /
时间跟文件走 / 副行不写年龄 / 未知写成「0 秒前」/ 跨天只写时分 / `_delays_stamp` 未知给 0 /
`zones_view` 不带时间字段 / `delaysStampText` 未知编「刚测的」/ 缓存卡把 0/0 写成「0/0 可用」。

## 没做（边界）

- **节点表的每行延迟**仍不单独标时间：那张表的「可用/超时/未测」与旁边的「上次测速」卡同源，
  这一轮只把卡片与两个决策面（分区、链式）说清；要按行标年龄是另一件事。
- 不动 `runtime/*`、不重启、不部署：线上还是 `04647db`，新字段要等下次上线才在面板上出现
  （`cache_ts` / `cache_age_s` / `cache_stale` 都是新增字段，老调用方读不到就不显示，不会误报）。
